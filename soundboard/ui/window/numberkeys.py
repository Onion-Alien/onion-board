"""Play by number (Settings → Hotkeys, off by default): hold a key, type a sound's number,
let go, and it plays, with no hotkey set on the sound. The number is the sound's place in
the category showing (its tab, picked by click, hotkey or the overlay's R), in the order
the pads are in: always 1, 2, 3... with no gaps. Or its place in All, whatever is showing
(cfg.number_all); sounds hidden from All come after the rest then. The cards and the
overlay's tiles show it.

Each digit is an ordinary hotkey (Alt+5) registered after every other one, so a key that
already does something keeps doing it (or, with cfg.number_hotkeys_first off, the digits
win: `register`). While a number is typed, a small list can show the sounds it can still
become (numberlist.py, cfg.number_list).

The key can be one of your own too (cfg.number_hotkey: a key, a gamepad button or a MIDI
pad). Its digits are bare keys then, so they're only hotkeys while it's held, and only for
us: a game mustn't switch weapons on them. Letting go of the held key ends the number: #5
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
from soundboard.sounds.config import NUMBER_CUSTOM
from soundboard.ui.window.controller import Controller
from soundboard.ui.window.numberlist import NumberList

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

DIGIT = "__digit__:"   # hotkey action prefix: this digit of a number being typed
HOLD = "__numhold__"   # hotkey action: the key of your own went down
STOP = "__stop__"      # Stop everything: no digit ever takes its key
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


def own_combos(key: str) -> dict[str, str]:
    """The same while a key of your own is held: the bare digits, or with its Ctrl, Alt..."""
    parsed = None if winkeys.from_device(key) else winkeys.parse(key)
    mods = winkeys.combo_name(parsed[0], ord("A"))[:-1] if parsed else ""   # "ctrl+alt+"
    rows = ("",) if "alt" in mods or "shift" in mods else ("", "num ")
    return {c: f"{DIGIT}{d}" for row in rows for d in range(10)
            if winkeys.parse(c := f"{mods}{row}{d}") != parsed}


class NumberKeys(Controller):
    """The numbers of one MainWindow's sounds, and the one being typed."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self._order: list[str] = []        # every sound, in the board's order
        self._ids: list[str] = []          # the ones with a number: #1 first
        self._numbers: dict[str, int] = {}
        self._typed = ""
        self.list: NumberList | None = None   # made the first time it shows
        self._holding = False                 # the key of your own is down
        self._let_go = False                  # ...a gamepad's or MIDI pad's came up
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
        if self._typed:
            self._show_list()

    def number(self, sid: str) -> int:
        """The number that plays this sound: 0 while numbers are off, or when it isn't in
        the category they count."""
        return self._numbers.get(sid, 0)

    # ------------------------------------------------------------------ typing one
    def digit(self, action: str):
        """One of combos()'s keys was pressed."""
        self._typed += action[len(DIGIT):]
        self._show_list()
        if not self._watch.isActive():
            self._watch.start()

    def matches(self, typed: str) -> list[tuple[int, str]]:
        """(number, sound id) of every sound whose number starts with `typed`, lowest
        first: the one it is now, then what more digits would make it."""
        start = typed.lstrip("0")   # (05 plays #5)
        if not start:
            return []
        out, low, high = [], int(start), int(start) + 1
        while low <= len(self._ids):
            out += [(n, self._ids[n - 1]) for n in range(low, min(high, len(self._ids) + 1))]
            low, high = low * 10, high * 10
        return out

    def _show_list(self):
        mw = self.mw
        if not mw.cfg.number_list:
            return
        if self.list is None:
            self.list = NumberList(mw.overlay)
        if not self.list.isVisible():
            usage.used("number-list-shown")
        names = {m.id: m.name for m in mw.cfg.sounds}
        self.list.present(self._typed[:MAX_DIGITS + 1],
                          [(n, names.get(sid, "")) for n, sid in self.matches(self._typed)])

    def shutdown(self):
        self._watch.stop()
        if self.list is not None:
            self.list.close()
            self.list.deleteLater()
            self.list = None

    def own_key(self) -> str:
        """The key of your own that's held, "" while it's one of NUMBER_HOLDS or not set."""
        cfg = self.mw.cfg
        return cfg.number_hotkey if cfg.number_keys == NUMBER_CUSTOM else ""

    def _combos(self) -> dict[str, str]:
        if self.mw.cfg.number_keys != NUMBER_CUSTOM:
            return combos(self.mw.cfg.number_keys)
        return own_combos(key) if (key := self.own_key()) else {}

    def hold(self):
        """The key of your own went down (Windows can say so twice): the digits are ours."""
        if self._holding or not self.own_key():
            return
        self._holding, self._let_go, self._typed = True, False, ""
        self.mw.hkctl.register_hotkeys()
        self._watch.start()

    def released(self, action: str):
        """A hotkey came up. A keyboard's is watched by _look instead: registering the
        digits can say this one is up while it's still down."""
        if action == HOLD and winkeys.from_device(self.own_key()):
            self._let_go = True

    def _held(self) -> bool:
        """Is the key to hold still down?"""
        if self._holding:
            key = self.own_key()
            if winkeys.from_device(key):
                return not self._let_go
            parsed = winkeys.parse(key)
            return parsed is not None and winkeys.is_down(parsed[1])
        parsed = winkeys.parse(f"{self.mw.cfg.number_keys or 'alt'}+0")
        want = parsed[0] if parsed else 0
        return winkeys.held_mods() & want == want

    def _look(self):
        if self._held():
            return
        self._watch.stop()
        if self._holding:   # the digits go back to the game
            self._holding = False
            self.mw.hkctl.register_hotkeys()
        typed, self._typed = self._typed, ""
        if self.list is not None:
            self.list.hide()
        if typed and self.mw.cfg.number_keys and self.mw.hkctl.hotkeys_on:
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

    def set_own_key(self, combo: str):
        """Settings → Hotkeys: the key of your own to hold. It does only this one thing."""
        hk = self.mw.hkctl
        good = hk._valid_hotkey(combo)
        if not good or hk.keeps_stop_key(good):
            hk.register_hotkeys()   # the capture paused them
            return
        lost = hk._take_everywhere(good, keep="number_hotkey")
        self.mw.cfg.number_hotkey = good
        self.set_held(NUMBER_CUSTOM)
        hk._say_taken(good, _("Play by number"), lost)
        hk.everyday_note(good)

    def set_all(self, on: bool):
        """Settings → Hotkeys: number the sounds in All always, or in the open category."""
        self.mw.cfg.number_all = on
        log.info("play by number: counts %s", "All" if on else "the open category")
        self.mw._save_now()
        self.renumber()

    def set_list(self, on: bool):
        """Settings → Hotkeys: show the sounds a number can still become while it's typed."""
        self.mw.cfg.number_list = on
        log.info("play by number: list %s", "on" if on else "off")
        self.mw._save_now()

    def set_hotkeys_first(self, on: bool):
        """Settings → Hotkeys: on a key that's both, the hotkey set on it works, or the digit."""
        self.mw.cfg.number_hotkeys_first = on
        log.info("play by number: %s first", "hotkeys" if on else "digits")
        self.mw._save_now()
        self.mw.hkctl.register_hotkeys()

    def register(self, mapping: dict[str, str]):
        """Put the digits' keys in with the other hotkeys (combo -> action): all the time,
        or while the key of your own is held."""
        cfg = self.mw.cfg
        if key := self.own_key():
            mapping.setdefault(key, HOLD)
        if cfg.number_keys == NUMBER_CUSTOM and not self._holding:
            return
        for combo, action in self._combos().items():
            if cfg.number_hotkeys_first or mapping.get(combo) == STOP:
                mapping.setdefault(combo, action)
            else:
                mapping[combo] = action

    def over(self, layer: dict[str, str]) -> dict[str, str]:
        """The digits that go before the open overlay's `layer`: with the key of your own
        held, 5 is a number and not its tile."""
        return {c: a for c, a in self._combos().items() if c in layer} if self._holding else {}

    def takes(self, combo: str) -> bool:
        """Is `combo` one of the digits' keys?"""
        mine = {winkeys.parse(c) for c in self._combos()}
        return bool(mine) and not winkeys.from_device(combo) and winkeys.parse(combo) in mine

    def clashes(self) -> list[str]:
        """The digits' keys that are also a hotkey."""
        mw = self.mw
        used = [*mw.hkctl._global_combos(), *(m.hotkey for m in mw.cfg.sounds if m.hotkey)]
        return list(dict.fromkeys(c for c in used if self.takes(c)))
