"""In-game overlay: a small HUD of sound tiles that pops up over a game on a hotkey.

The overlay never takes focus, so the game keeps its keyboard and mouse the whole
time. Its keys are global hotkeys (RegisterHotKey, see winkeys) claimed only while
it's up: the number keys play a tile, Q / E flip pages, R switches category, 0 stops
everything, . pauses, L / M / V switch Live, the mic and the voices, Esc closes.
When it closes, the keys go straight back to the game.
It takes clicks too (a tile plays, the buttons along the bottom) without
ever taking focus, for games that give you a mouse cursor.

Pages are the Sounds tab's pads in order, nine at a time, so dragging pads around
there rearranges the overlay too. It shows the category the Sounds tab shows;
switching category here switches it there too. That's "Follow Sounds". A preset
(the overlay editor's Sounds tab) shows its own nine sounds instead, one per number key. It
has one page, so Q / E are left to the game. P goes through the presets (and Follow
Sounds); the name of what's showing is at the top, with an arrow either side to click
through them.

A gamepad can open and drive it too (overlaypad.py).

It opens on the game's monitor, or on a monitor picked in Settings, at one of nine
spots or wherever it was last dragged to: drag it by any empty part (the title, the
edges) and it stays there: its nearest corner is kept as a fraction of the monitor, so it
survives a change of resolution and doesn't move with the overlay's size.

A view is how it looks: which parts show, its size, background and place. The first is on
the overlay's hotkey; more can be made (overlayeditor.py), each on a key of its own that
opens the same sounds its way. Pressing another view's key while it's open switches to it.

In exclusive fullscreen a game can cover the overlay, and Windows doesn't say whether it
does, so it opens "blind" too: a low beep says it may not show, and short beeps in your
headphones confirm the keys. The board says how to see it, for when you're back at it.
"""
from __future__ import annotations

import logging
import math
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import (QRect, QTimer)
from PySide6.QtGui import (QGuiApplication)
from PySide6.QtWidgets import QAbstractButton, QApplication

from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.sounds import library
from soundboard.control.hotkeys import winkeys
from soundboard.ui.kit.layout import fit
from soundboard.features.sounds.overlays.overlaylayout import EXTRAS
from soundboard.features.sounds.overlays.overlaypad import PadControl
from soundboard.features.sounds.overlays.overlaysettings import (  # noqa: F401
    AUTOHIDE,
    CLOSE_DELAY_MS,
    DRAG_START_PX,
    find_screen,
    FLASH_S,
    HOLD_POLL_MS,
    KEY_CHOICES,
    KEY_EXTRAS,
    key_label,
    KEYSETS,
    Look,
    MODES,
    monitor_choices,
    MONITOR_GAME,
    MONITOR_CURSOR,
    MONITOR_PRIMARY,
    OPACITY_MIN,
    OverlaySettings,
    pick_screen,
    place,
    POSITIONS,
    preset_cells,
    SCALE_MIN,
    SCALE_MAX,
    screen_key,
    SLOTS,
    spot_of,
    SWITCH_KEYS,
    tile_digit,
    View,
)

if TYPE_CHECKING:
    from soundboard.features.sounds.overlays.overlaywindow import OverlayWindow

log = logging.getLogger(__name__)

HIDDEN_CUE = (392, 0, 262, 262)   # the overlay can't show over this game: falling, low


class Overlay:
    """What the overlay does; `OverlayWindow` only draws it.

    `host` is the main window. Used: host.cfg (sounds, categories, category,
    overlay_hotkey), host.audio, host.playctl.press(sid), host.hkctl.on_hotkey('__stop__' /
    '__pause__'), host.hkctl.register_hotkeys() (which asks `layer()` for the extra keys),
    host.hkctl.on_hotkey('__mic__' / '__voices__'), host.set_sending(on), host.engine, host.voice,
    host.tabctl.tab_on('voice'), host.playctl.cue(kind or notes) and
    host.catctl.set_category(name) (the category key)."""
    ACTION = "__overlay__"
    VIEW = "__ovview:"     # + a view's id: its own hotkey
    PREFIX = "__ov:"

    def __init__(self, host, settings: dict | None = None):
        from soundboard.features.sounds.overlays.overlaywindow import _AnyInput
        self.host = host
        self.s = OverlaySettings.from_dict(settings)
        self.view = ""                # the view on the window ("" = the first)
        self.page = 0
        self._sounds: tuple | None = None   # (key, sounds()) cached
        self.is_open = False
        self.blind = False            # open, but maybe unseen (exclusive fullscreen)
        self.by_click = False         # opened from Settings: no key is held, acts like toggle
        self.flash: tuple[int, float] | None = None   # (tile, until) just picked
        self._window: OverlayWindow | None = None
        self._hold_vk: int | None = None
        self._autohide = QTimer()
        self._autohide.setSingleShot(True)
        self._autohide.timeout.connect(self.close)
        self._close_soon = QTimer()
        self._close_soon.setSingleShot(True)
        self._close_soon.timeout.connect(self.close)
        self._hold = QTimer()
        self._hold.timeout.connect(self._poll_hold)
        self._preview_end = QTimer()
        self._preview_end.setSingleShot(True)
        self._preview_end.timeout.connect(self._end_preview)
        self._previewing = False
        self._preview_on = None   # the monitor it shows on (None: the one the view opens on)
        self._preview_watch = _AnyInput(self._end_preview)
        self.listeners: list = []     # called (no args) after a drag or a preset switch
        self._tiles: tuple | None = None   # (key, tiles()) cached
        self.pad = PadControl(self)
        self._told_hidden = False     # said once a run: a game was in exclusive fullscreen

    @property
    def keyset(self) -> dict:
        return KEYSETS[self.s.keys]

    @property
    def window(self) -> OverlayWindow:
        from soundboard.features.sounds.overlays.overlaywindow import OverlayWindow
        if self._window is None:
            self._window = OverlayWindow(self)
        return self._window

    # ------------------------------------------------------------------ pages
    def sounds(self) -> list:
        """The sounds of the category the Sounds tab shows (all of them for ""). Kept
        until sounds_changed() or the category / sound list changes: a paint asks
        several times, and a big library made each ask a full pass."""
        cfg = self.host.cfg
        key = (cfg.category, cfg.subcategory, id(cfg.sounds), len(cfg.sounds),
               tuple(cfg.hidden_from_all))
        if self._sounds is None or self._sounds[0] != key:
            self._sounds = (key, [m for m in cfg.sounds
                                  if library.in_view(m.tags, cfg.category, cfg.subcategory,
                                                  cfg.hidden_from_all)])
        return self._sounds[1]

    def sounds_changed(self):
        """A sound was added, removed, moved or put in / out of a category."""
        self._sounds = None
        self._tiles = None

    def pages(self) -> int:
        if self.preset() is not None:
            return 1
        return max(1, math.ceil(len(self.sounds()) / SLOTS))

    def page_sounds(self) -> list:
        self.page = min(self.page, self.pages() - 1)
        return self.sounds()[self.page * SLOTS:(self.page + 1) * SLOTS]

    # ------------------------------------------------------------------ presets
    def preset(self) -> dict | None:
        """The preset showing, or None when it follows the Sounds tab."""
        return next((p for p in self.s.presets if p["id"] == self.s.preset), None)

    def look(self, view: str = "") -> Look:
        """What a view hides and where it opens ("" = the first)."""
        return self.s.view(view)

    def scale(self, view: str = "") -> int:
        """In the first view, presets without a size of their own follow its slider. The
        others have one size for every preset."""
        return self._look_or_presets("scale", view)

    def opacity(self, view: str = "") -> int:
        """The background's, %: the same way."""
        return self._look_or_presets("opacity", view)

    def _look_or_presets(self, key: str, view: str) -> int:
        look = self.s.view(view)
        mine = getattr(look, key)
        return mine if look is not self.s else (self.preset() or {}).get(key, mine)

    def colours(self) -> tuple[str, str]:
        """(behind the tiles, the tiles) as "#rrggbb": the preset's own, else the ones
        for the whole overlay, "" for the theme's."""
        p = self.preset() or {}
        return p.get("bg") or self.s.bg, p.get("tile") or self.s.tile

    def grid(self) -> tuple[int, int]:
        """(columns, rows) of tiles: the preset's, or 3 × 3 for the Sounds tab's pads."""
        p = self.preset()
        return (3, 3) if p is None else (p["cols"], p["rows"])

    def cells(self) -> list[tuple[int, str | None]]:
        """Each tile in reading order: (its slot, the key that plays it or None)."""
        p = self.preset()
        if p is None:
            return list(enumerate(self.keyset["slots"]))
        return preset_cells(p, self.keyset)

    def tile_key(self, tile: int) -> str | None:
        """The key on tile `tile`, or None (a big preset's tiles past nine: click only)."""
        cells = self.cells()
        return cells[tile][1] if 0 <= tile < len(cells) else None

    def tiles(self) -> list:
        """What's on each tile, in reading order: a sound, or None for an empty one
        (past the last sound of a page, a preset's empty slot, or a sound since deleted).
        Kept until the sound list, the page or the preset changes (a paint asks often)."""
        cfg, p = self.host.cfg, self.preset()
        if p is None:
            key = ("page", id(self.sounds()), self.page, self.pages())
        else:
            key = ("preset", id(cfg.sounds), len(cfg.sounds), tuple(p["slots"]), p["cols"],
                   p["rows"], self.s.keys)
        if self._tiles is None or self._tiles[0] != key:
            if p is None:
                out = list(self.page_sounds())
                out += [None] * (SLOTS - len(out))
            else:
                by_id = {m.id: m for m in cfg.sounds}
                slots = p["slots"]
                out = [by_id.get((slots[si] if si < len(slots) else None) or "")
                       for si, __ in self.cells()]
            self._tiles = (key, out)
        return self._tiles[1]

    def number(self, meta) -> int:
        """The number that plays this sound (hkctl.numbers), 0 while that's off."""
        numbers = getattr(getattr(self.host, "hkctl", None), "numbers", None)
        return numbers.number(meta.id) if numbers is not None and meta is not None else 0

    def has_sounds(self) -> bool:
        """Anything to pick at all (any page, or any slot of the preset)?"""
        if self.preset() is None:
            return bool(self.sounds())
        return any(self.tiles())

    def set_preset(self, pid: str, save: bool = True):
        """Show preset `pid` ("" = follow the Sounds tab) and remember it."""
        if pid and pid not in {p["id"] for p in self.s.presets}:
            pid = ""
        if pid == self.s.preset:
            return
        was = self.grid(), self.scale(self.view)
        self.s.preset = pid
        self.page = 0
        self.flash = None
        self._tiles = None
        if self.is_open:
            self.host.hkctl.register_hotkeys()   # Q / E and R mean other things now
        if save:
            setter = getattr(self.host, "set_option", None)
            if setter is not None:
                setter("overlay", self.s.to_dict())
        for cb in list(self.listeners):
            cb()
        if self._window is not None:
            if (self.grid(), self.scale(self.view)) != was:
                self._again()   # another shape: another size
            self._window.refit()

    def cycle_preset(self, step: int):
        """Follow Sounds → the first preset → … → the last → Follow Sounds."""
        views = ["", *(p["id"] for p in self.s.presets)]
        if len(views) < 2:
            self._touch()
            return
        i = views.index(self.s.preset) if self.s.preset in views else 0
        i = (i + step) % len(views)
        self.set_preset(views[i])
        usage.used("overlay-preset-switched")
        if self.blind:   # 1 low beep for Follow Sounds, 2 for the first preset, …
            beeps = min(i + 1, 6)
            self.host.playctl.cue(tuple(f for __ in range(beeps) for f in (880, 0)))
        self._touch()

    # ------------------------------------------------------------------ views
    def view_ids(self) -> list[str]:
        return ["", *(v.id for v in self.s.views)]

    def view_key(self, view: str) -> str:
        """The hotkey that opens view `view`, "" = none."""
        look = self.s.view(view)
        return look.key if isinstance(look, View) else self.host.cfg.overlay_hotkey or ""

    def view_pad(self, view: str) -> str:
        """The gamepad button that opens it as well, "" = none."""
        look = self.s.view(view)
        return look.pad if isinstance(look, View) else self.host.cfg.overlay_pad_hotkey or ""

    def view_action(self, view: str) -> str:
        return self.VIEW + view if view else self.ACTION

    def show_view(self, view: str):
        """Another view's key while it's open: the same sounds, looking its way."""
        self.view = view
        self._hold.stop()        # held open by the key or button pressed last
        self.pad.opening(False)
        if not self.toggling and not self.pad.held:
            self._hold_key()
        self.host.hkctl.register_hotkeys()   # (hold mode: with that key's Ctrl / Alt)
        if self.blind:           # 1 beep for the first view, 2 for the second, …
            beeps = self.view_ids().index(view) + 1
            self.host.playctl.cue(tuple(f for __ in range(beeps) for f in (1320, 0)))
        self.window.present()
        self._touch()

    # ------------------------------------------------------------------ keys
    def layer(self) -> dict[str, str]:
        """The keys to claim while open: combo -> action. They win over the app's
        other hotkeys for as long as the overlay is up."""
        if not self.is_open:
            return {}
        ks = self.keyset
        keys = {k: f"{self.PREFIX}slot:{i}" for i, (__, k) in enumerate(self.cells()) if k}
        keys.update({ks["stop"]: f"{self.PREFIX}stop", ks["pause"]: f"{self.PREFIX}pause",
                     "esc": f"{self.PREFIX}close"})
        if self.preset() is None:   # (a preset has one page)
            keys.update({ks["prev"]: f"{self.PREFIX}prev", ks["next"]: f"{self.PREFIX}next"})
        # only claimed when there's something to switch to
        if self.host.cfg.categories and self.preset() is None:
            keys[ks["cat"]] = f"{self.PREFIX}cat"
        if self.s.presets:
            keys[ks["preset"]] = f"{self.PREFIX}preset"
        keys.update({SWITCH_KEYS[name]: f"{self.PREFIX}{name}" for name in self.switches()})
        out = dict(keys)
        if self.s.mode == "hold":
            # while ctrl+alt+O is held, "1" arrives as ctrl+alt+1: claim that too
            parsed = winkeys.parse(self.view_key(self.view))
            if parsed and parsed[0]:
                mods = winkeys.combo_name(parsed[0], ord("A"))[:-1]   # "ctrl+alt+"
                for k, act in keys.items():
                    out.setdefault(mods + k, act)
        # the views' own hotkeys (say Num 0 with the numpad keys) keep closing and switching
        for view in self.view_ids():
            out.pop(self.view_key(view), None)
        out.update(self.pad.layer())
        return out

    def handle(self, action: str) -> bool:
        """Take a fired hotkey action if it's ours. True if it was."""
        if action == self.ACTION:
            self.trigger()
            return True
        if action.startswith(self.VIEW):
            if (view := action[len(self.VIEW):]) in self.view_ids():
                self.trigger(view)
            return True
        if not action.startswith(self.PREFIX):
            return False
        if not self.is_open:
            return True           # a key press that raced the close: drop it
        what = action[len(self.PREFIX):]
        if self.pad.handle(what):
            return True
        if what.startswith("slot:"):
            self.pick(int(what[5:]))
        elif what in ("prev", "next"):
            if self.preset() is None:   # (never out of a preset: that's P and the arrows)
                self.flip(-1 if what == "prev" else 1)
        elif what in ("preset", "preset-back"):   # (back: only the arrow by its name)
            self.cycle_preset(1 if what == "preset" else -1)
        elif what == "cat":
            if self.preset() is None:
                self.next_category()
        elif what == "stop":
            self.host.hkctl.on_hotkey("__stop__")
            self._touch()
        elif what == "pause":
            self.host.hkctl.on_hotkey("__pause__")
            self._touch()
        elif what in SWITCH_KEYS:
            self.flip_switch(what)
        elif what in EXTRAS:
            self.do(what)
        elif what == "close":
            self.close()
        return True

    def released(self, action: str):
        """A key or button of ours came up."""
        if action == self.view_action(self.view):
            self.pad.let_go()
        else:
            self.pad.released(action)

    def click(self, what: str):
        """A click on the window: "slot:N", "pause", "stop", a switch, or "preset" /
        "preset-back" (the arrows by the preset's name). Same as its key."""
        self.handle(self.PREFIX + what)

    def do(self, extra: str):
        """A click on a button that was added to the view (overlaylayout.EXTRAS)."""
        action = EXTRAS[extra][2]
        usage.used(f"overlay-do-{extra.removeprefix('do:')}")
        if extra == "do:shut":
            self.close()
            return
        if action:
            if extra == "do:saybox":
                self.close()   # it types in a box of its own, in the same place
            self.host.hkctl.on_hotkey(action)
            if extra in ("do:prevcat", "do:nextcat"):
                self.page, self.flash = 0, None
        elif self.preset() is None:
            self.flip(1 if extra == "do:nextpage" else -1)
        if self.is_open and self._window is not None:
            self._window.refit()
        self._touch()

    # ------------------------------------------------------------------ open / close
    @property
    def toggling(self) -> bool:
        """Open until closed (tap again, Esc, auto-hide), not until a key is let go."""
        return self.s.mode == "toggle" or self.by_click

    def trigger(self, view: str = ""):
        if not self.is_open:
            self.open(view=view)
        elif view != self.view:
            self.show_view(view)
        elif self.toggling:
            self.close()
        # hold mode: letting go closes it, a repeat press does nothing

    def open_by_click(self):
        """The Open overlay button: the same as the hotkey, minus the key to hold."""
        if self.is_open:
            self.close()
        else:
            self.open(by_click=True)

    def open(self, by_click: bool = False, view: str = ""):
        if self.is_open:
            return
        self._preview_end.stop()
        self._set_previewing(False)
        self.is_open = True
        self.view = view
        self.by_click = by_click
        self.flash = None
        self.blind = winkeys.exclusive_fullscreen()
        self.pad.opening(by_click)
        self.host.hkctl.register_hotkeys()      # claims layer()
        if self.blind:
            log.info("a game is in exclusive fullscreen: the overlay may be hidden")
            usage.used("overlay-blind")
            self.host.playctl.cue(HIDDEN_CUE)
            self._say_hidden()
        self.window.present()   # shown even then: some of those games let it through
        log.info("overlay opened at %s on %s", self.window.geometry().getRect(),
                 screen.name() if (screen := fit.screen_of(self.window)) else "?")
        usage.used("overlay-opened")
        if self.pad.active and not by_click:
            usage.used("overlay-gamepad")
        self._hold_vk = None
        if not self.toggling and not self.pad.held:
            self._hold_key()
        self._touch()

    def _hold_key(self):
        """Hold mode: open for as long as the view's key is down."""
        parsed = winkeys.parse(self.view_key(self.view))
        self._hold_vk = parsed[1] if parsed else None   # (a MIDI pad: hkctl says when)
        if parsed:
            self._hold.start(HOLD_POLL_MS)

    def close(self):
        if not self.is_open:
            return
        self.is_open = False
        self.pad.closing()
        for t in (self._autohide, self._close_soon, self._hold):
            t.stop()
        self.host.hkctl.register_hotkeys()      # the keys go back to the game
        if self.blind:
            self.host.playctl.cue("stop")
        if self._window is not None:
            self._window.dismiss()

    def _say_hidden(self):
        """The game may be covering the overlay (Windows can't say), so what to do about it
        is on the board, until it's read."""
        tell = getattr(self.host, "tell", None)
        if tell is None or self._told_hidden:
            return
        self._told_hidden = True
        tell(_("Your game may be hiding the overlay"),
             _("This game runs in exclusive full screen, which can cover the overlay. If you "
               "can't see it, pick Borderless or Windowed in the game's video settings. The "
               "overlay's keys still play your sounds."),
             "warn", 0, key="overlay-hidden")

    def _poll_hold(self):
        if self._hold_vk is not None and not winkeys.is_down(self._hold_vk):
            self.close()

    def _touch(self):
        """Something happened: push the auto-hide back."""
        if self.is_open and self.toggling and self.s.autohide \
                and not self._close_soon.isActive():
            self._autohide.start(self.s.autohide * 1000)

    # ------------------------------------------------------------------ actions
    def pick(self, tile: int):
        tiles = self.tiles()
        if not 0 <= tile < len(tiles) or tiles[tile] is None:
            self._touch()
            return
        self.host.playctl.press(tiles[tile].id)
        self.flash = (tile, time.monotonic() + FLASH_S)
        if self._window is not None:
            self._window.update()
        if self.toggling and self.s.close_after_play:
            self._autohide.stop()
            self._close_soon.start(CLOSE_DELAY_MS)
        else:
            self._touch()

    def flip(self, step: int):
        n = self.pages()
        self.page = (self.page + step) % n
        self.flash = None
        if self.blind and n > 1:     # 1 beep for page 1, 2 for page 2, …
            beeps = min(self.page + 1, 6)
            self.host.playctl.cue(tuple(f for __ in range(beeps) for f in (1175, 0)))
        if self._window is not None:
            self._window.refit()
        self._touch()

    def switches(self) -> dict[str, bool]:
        """The switches to show and whether each is on: Live (others hear you), your mic,
        and what changes your voice (not with the Voice tab off, or before any voice was
        picked: there'd be nothing to turn on)."""
        host = self.host
        out = {"live": bool(host.engine.sending), "mic": bool(host.cfg.mic_enabled)}
        if host.tabctl.tab_on("voice"):
            on = bool(host.voice.voices_on())
            if on or host.voice.back_keys():
                out["voice"] = on
        return out

    def flip_switch(self, name: str):
        on = self.switches().get(name)
        if on is None:
            return
        if name == "live":
            self.host.set_sending(not on)
            self.host.playctl.cue("stop" if on else "start")
        else:   # (they beep themselves)
            self.host.hkctl.on_hotkey({"mic": "__mic__", "voice": "__voices__"}[name])
        if self.switches().get(name) == (not on):
            usage.used(f"overlay-{name}")
        if self._window is not None:
            self._window.update()
        self._touch()

    def next_category(self):
        """All → the first category → … → the last → All again."""
        cats = ["", *self.host.cfg.categories]
        cur = self.host.cfg.category
        i = cats.index(cur) if cur in cats else 0
        self.host.catctl.set_category(cats[(i + 1) % len(cats)])
        self.page = 0
        self.flash = None
        if self.blind:
            self.host.playctl.cue("saved")
        if self._window is not None:
            self._window.refit()
        self._touch()

    # ------------------------------------------------------------------ host hooks
    def apply(self, settings: dict):
        """New settings from the Settings window."""
        self.s = OverlaySettings.from_dict(settings)
        self._tiles = None
        if self.view not in self.view_ids():   # it was deleted
            self.view = ""
        if self.is_open:
            self.host.hkctl.register_hotkeys()
        self._again()        # new size / position

    def _again(self):
        """Put it in place again, if it's up. Not one that is fading out: that brought it
        back, with nothing left to close it."""
        if self._window is not None and (self.is_open or self._previewing):
            self._window.present(self._preview_on if self._previewing else None)

    def preview_button(self, button: QAbstractButton, view=lambda: "", in_place: bool = False):
        """`button` shows the preview, and closes it if it's up. It comes up on the monitor
        `button` is on, not on the game's; `in_place`: on the one picked for the view."""
        was_up = False

        def pressed():   # (the press itself ends the preview, before the click arrives)
            nonlocal was_up
            was_up = self._previewing

        def clicked():
            if was_up:
                self._end_preview()
                return
            picked = self.s.view(view()).monitor not in (MONITOR_GAME, MONITOR_CURSOR)
            self.preview(6, view(), None if in_place and picked else fit.screen_of(button))
        button.pressed.connect(pressed)
        button.clicked.connect(clicked)

    def preview(self, seconds: float = 3.0, view: str = "", on=None):
        """Show the overlay (without claiming any keys) so its look can be judged. Only
        to look at: clicks pass through it, and any click or key in the app ends it
        (Settings is modal, so a click on the overlay itself only made Windows ding).
        Open the real overlay to try it or drag it. `on`: the monitor to show it on."""
        if self.is_open:
            return
        self.view = view
        self._preview_on = on
        self.window.present(on)
        self._set_previewing(True)
        self._preview_end.start(int(seconds * 1000))

    def _set_previewing(self, on: bool):
        if on == self._previewing:
            return
        self._previewing = on
        app = QApplication.instance()
        if app is not None:
            (app.installEventFilter if on else app.removeEventFilter)(self._preview_watch)
        w = self._window
        if w is not None and QGuiApplication.platformName() == "windows":
            winkeys.set_click_through(int(w.winId()), on)

    def keep_preview(self):
        """The mouse is on the preview (say, dragging it into place): keep it up."""
        if not self.is_open and self._preview_end.isActive():
            self._preview_end.start(3000)

    def dropped(self, rect: QRect, screen, placed_on):
        """The window was dragged to `rect` on `screen` (it had opened on `placed_on`):
        its view opens exactly there from now on, and that's saved. With more than one
        monitor that one becomes its monitor (Settings can have it follow the game)."""
        look = self.s.view(self.view)
        self.pin(look, screen.geometry(), rect)
        if look.monitor != MONITOR_GAME or screen is not placed_on \
                or len(QGuiApplication.screens()) > 1:
            look.monitor = screen_key(screen)
        save = getattr(self.host, "set_option", None)
        if save is not None:
            save("overlay", self.s.to_dict())
        for cb in list(self.listeners):
            cb()
        self.keep_preview()
        self._touch()

    @staticmethod
    def pin(look: Look, geo: QRect, rect: QRect):
        """`look` opens where `rect` is on the monitor at `geo`, whatever its size."""
        look.position, look.spot = "custom", spot_of(geo, rect)
        room_w, room_h = geo.width() - rect.width(), geo.height() - rect.height()
        look.x = min(max((rect.left() - geo.left()) / room_w, 0.0), 1.0) if room_w > 0 else 0.5
        look.y = min(max((rect.top() - geo.top()) / room_h, 0.0), 1.0) if room_h > 0 else 0.0

    def _end_preview(self):
        self._preview_end.stop()
        self._set_previewing(False)
        if not self.is_open and self._window is not None:
            self._window.dismiss()

    def tick(self, playing: dict):
        """Called by the main window's UI timer. Repaints only while visible."""
        w = self._window
        if w is not None and w.isVisible():
            w.set_playing(playing)

    def shutdown(self):
        for t in (self._autohide, self._close_soon, self._hold, self._preview_end):
            t.stop()
        self._set_previewing(False)
        self.is_open = False
        self.pad.closing()
        if self._window is not None:
            self._window.close()
            self._window.deleteLater()
            self._window = None
