"""Hotkey names and the key picker: the global hotkey actions, how a combo reads
("Ctrl+1"), and the window that asks for one. Pads, menus, Edit sound and Settings
all use them; they live here so none of those has to load the Settings window."""
from __future__ import annotations

import html
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QLayout, QSizePolicy, QVBoxLayout, QWidget

from soundboard.control.hotkeys import midi, pads as gamepads, winkeys
from soundboard.ui.kit.appearance import theme
from soundboard.i18n import _
from soundboard.control.hotkeys.winkeys import Hotkeys


# Global hotkey actions: (config attribute, action id, label, what it does).
# Grouped for the Settings window; the action ids go to HotkeyControl.on_hotkey.
# in Settings' order: what most people set first
HOTKEY_GROUPS = [
    (_("Overlay"), [
        ("overlay_hotkey", "__overlay__", _("Open the in-game overlay"),
         _("Sound tiles over your game; pick one with the number keys. See the Overlay tab.")),
        ("overlay_pad_hotkey", "__overlay__", _("Open the overlay with a gamepad"),
         _("A button on a controller, so your keyboard hotkey still works too.")),
    ]),
    (_("Sounds"), [
        ("stop_hotkey", "__stop__", _("Stop everything"),
         _("Stops every sound, the radio and every program, and turns the voices off.")),
        ("stop_sounds_hotkey", "__stopsounds__", _("Stop all sounds"),
         _("Stops every sound and empties Up next. The radio, your programs and your voices "
           "carry on.")),
        ("pause_hotkey", "__pause__", _("Pause / resume sounds"),
         _("Pauses everything playing; press again to carry on.")),
        ("skip_hotkey", "__skip__", _("Skip to the next sound"),
         _("Stops the sound playing and starts the next one in Up next. With nothing "
           "waiting, it just stops the sound.")),
        ("random_hotkey", "__random__", _("Play a random sound"),
         _("From the category showing (All = any sound), never the same one twice in a row. "
           "A category can have its own: right-click its tab.")),
        ("last_hotkey", "__last__", _("Play the last sound again"),
         _("Whatever played last, from a pad, a hotkey or the random key.")),
        ("vol_up_hotkey", "__volup__", _("Sounds louder"),
         _("Turns your sounds up by 10% (what others hear and what you hear).")),
        ("vol_down_hotkey", "__voldown__", _("Sounds quieter"),
         _("Turns your sounds down by 10%.")),
    ]),
    (_("Mic and voice"), [
        ("mic_hotkey", "__mic__", _("Send my mic on / off"),
         _("Others hear your voice with the sounds, or only the sounds.")),
        ("clean_hotkey", "__clean__", _("Clean mic on / off"),
         _("Turn it off while you play an instrument or sing into your mic, so the music "
           "isn't taken out as noise, then back on. Sounds from Onion Board are never "
           "cleaned.")),
        ("voice_hotkey", "__voice__", _("Voice changer on / off"),
         _("Turns the voice changer on with the voice picked on the Voice tab, or off.")),
        ("voices_hotkey", "__voices__", _("All voices on / off"),
         _("The Voice tab's Voices switch: turns off everything changing your mic (the "
           "voice changer, the AI voice, the computer voice, translating), and the next "
           "press brings exactly those back.")),
        ("voice_hold_hotkey", "__voicehold__", _("Change my voice while held"),
         _("The voice changer is on only while you hold this key down.")),
        ("voice_random_hotkey", "__voicerandom__", _("Random voice"),
         _("Turns the voice changer on with a voice picked at random from the ones the "
           "Voice tab shows (your favorites, when Favorites is picked).")),
        ("say_clip_hotkey", "__sayclip__", _("Say what I copied"),
         _("Copy some text anywhere (Ctrl+C), press this key, and the computer voice says "
           "it to others. Longer text is said a line at a time.")),
        ("say_box_hotkey", "__saybox__", _("Quick-type box"),
         _("Opens a small box on top of what you're in: type a line and press Enter, and "
           "the computer voice says it. The box goes and you're back where you were. "
           "Not over games in exclusive full screen.")),
    ]),
    (_("Categories"), [
        ("next_cat_hotkey", "__nextcat__", _("Next category"),
         _("Shows the next category's pads. The random-sound key and the overlay follow it, "
           "so one key plays a random sound from whichever category you switched to.")),
        ("prev_cat_hotkey", "__prevcat__", _("Previous category"),
         _("Shows the category before it.")),
    ]),
    (_("Window"), [
        ("show_hotkey", "__show__", _("Open Onion Board"),
         _("Brings Onion Board to the front from anywhere, even when it's minimized or its "
           "window is closed.")),
    ]),
    (_("Turn hotkeys off"), [
        ("hotkeys_off_hotkey", "__hotkeys__", _("All hotkeys off / on"),
         _("Turns every other hotkey off, so they type normally (in chat, say), and back "
           "on. Hotkeys are always on when Onion Board opens.")),
    ]),
    (_("Instant replay"), [
        ("replay_hotkey", "__replay__", _("Save what you just heard"),
         _("Turns instant replay on: the last 30 seconds of everything your PC plays (a "
           "friend in Discord, the game, a video; not Onion Board's own sounds) are kept "
           "in memory, and this key adds them to your Sounds as a pad. Nothing is saved "
           "until you press it. Clear the key to switch it off. Only keep clips of people "
           "who are fine with it: in some places, recording a call needs everyone's OK.")),
    ]),
]


HOTKEY_ACTIONS = [a for __, group in HOTKEY_GROUPS for a in group]
# each group's card heading icon, in HOTKEY_GROUPS' order
HOTKEY_GROUP_ICONS = ("gamepad", "sounds", "voice", "tag", "panel_open", "live_off",
                      "history")
assert len(HOTKEY_GROUP_ICONS) == len(HOTKEY_GROUPS)


def pretty_key(combo: str) -> str:
    if not combo:
        return ""
    if midi.is_midi(combo):
        return midi.pretty(combo)
    if gamepads.is_pad(combo):
        return gamepads.pretty(combo)

    def part(p: str) -> str:
        if len(p) > 1:
            return p.title()
        if not p.isalnum() and p in winkeys.VK:   # punctuation: as printed on this keyboard
            return (winkeys.key_char(winkeys.VK[p]) or p).upper()
        return p.upper()
    return "+".join(part(p.strip()) for p in combo.split("+"))


def midi_failed_text(devices: list[str]) -> str:
    """MIDI devices that won't open (MidiIn.failed), in words."""
    return _("<span style='color:{status}'>Windows can't open {devices}, so its pads don't "
             "work. Unplug it and plug it back in. If that doesn't help, restart your "
             "PC.</span>", status=theme.status("warn"), devices=html.escape(", ".join(devices)))


if TYPE_CHECKING:   # (made by __getattr__ below, the first time it's asked for)
    HotkeyDialog: Any


def __getattr__(name: str):
    """HotkeyDialog is made the first time it's asked for: it's a modalframe.ModalDialog,
    and modalframe (-> panel -> pad) imports this module for pretty_key."""
    if name == "HotkeyDialog":
        cls = _make_dialog()
        globals()["HotkeyDialog"] = cls
        return cls
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _make_dialog():
    from soundboard.ui.kit.dialogs.modalframe import ModalDialog
    from soundboard.ui.kit.layout import fit

    class HotkeyDialog(ModalDialog):
        """Asks for a key combo, or (with `pads`) a hit on a MIDI pad controller.
        A gamepad's button counts as it's let go, so one held while another is pressed
        makes a pair; `gamepad_only`: nothing but those.
        `in_app`: a key only this window reads (a tab's), said as the hint; any key will
        do, it takes nothing from games."""

        def __init__(self, hotkeys: Hotkeys, parent=None, pads: bool = True, in_app: str = "",
                     gamepad_only: bool = False):
            super().__init__(parent, _("Press a gamepad button…") if gamepad_only else
                             _("Press the key or combo you want…"),
                             icon="gamepad" if gamepad_only else "keyboard", width=480)
            self.setWindowTitle(_("Set hotkey"))
            self.result_combo = None
            self._midi = hotkeys.midi if pads and not gamepad_only else None
            self._pads = hotkeys.pads if pads else None
            self._pad_only = gamepad_only
            self._pad_down: list[str] = []   # the gamepad's buttons held, in order
            # the hint and the pads' note in one box: a hidden row of its own in the card's
            # body made the card measure itself short and squash its button
            words = QWidget(self.frame)   # (with its parent: never a window of its own)
            col = QVBoxLayout(words)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(8)
            hint = in_app or (_("To use two, hold one and press the other.") if gamepad_only
                              else _("Works globally, even while in-game.  Esc = cancel."))
            self.hint = QLabel(hint, parent=words)
            self.hint.setObjectName("helpbody")
            self.pads_note = QLabel(parent=words)
            self.pads_note.setObjectName("muted")
            for lbl in (self.hint, self.pads_note):   # (a warning in them is coloured)
                lbl.setWordWrap(True)
                lbl.setMinimumWidth(1)   # (as add_text: its own guess made the card wider)
                col.addWidget(lbl)
            # the card's whole width: at its own (narrow) width the words wrapped in a
            # half-width column with an empty gap beside them
            words.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self.frame.add_widget(words)
            self.pads_note.hide()
            # only _refit and fit size it while it's open. Qt's layout did, to a height that
            # leaves out what words that wrap need: Windows gave it another height than
            # asked, and Qt warned ("Unable to set geometry")
            root = self.layout()
            assert root is not None   # (ModalDialog made it)
            root.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
            # a way out on screen too: it and the ✕ take no focus, so the keys pressed here
            # all go to the capture
            cancel = self.frame.add_button(_("Cancel"))
            cancel.clicked.connect(self.reject)
            for b in (cancel, self.frame.close_btn):
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                b.setAutoDefault(False)
                b.setDefault(False)
            self._warned_vk = None
            self._takes_keys = not hotkeys.share and not in_app   # read before pause() below
            hotkeys.pause()   # so pressing an existing hotkey here doesn't trigger it
            if self._midi is not None:
                self._midi.pressed.connect(self._on_pad)
                self._midi.busy_changed.connect(self._show_pads)
                self._midi.failed_changed.connect(self._show_pads)
                self._midi.capture(True)
                self.finished.connect(self._stop_pads)
            if self._pads is not None:
                self._pads.pressed.connect(self._on_button)
                self._pads.released.connect(self._on_button_up)
                self._pads.pads_changed.connect(self._show_pads)
                self._pads.capture(True)
                self.finished.connect(self._stop_gamepads)
            self._show_pads()

        def _show_pads(self, *__):
            found = self._midi.devices() if self._midi is not None else []
            busy = set(self._midi.busy) if self._midi is not None else set()
            failed = self._midi.failed if self._midi is not None else []
            free = [d for d in found if d not in busy and d not in failed]
            lines = []
            if free:
                lines.append(_("…or hit a pad on {devices}.", devices=", ".join(free)))
            if busy:
                warn = theme.status("warn")
                lines.append(_("<span style='color:{warn}'>{devices} is open in another program "
                               "(a music app?), so its pads can't be used here. Close that "
                               "program and it's picked up in a few seconds.</span>",
                               warn=warn, devices=", ".join(sorted(busy))))
            if failed:
                lines.append(midi_failed_text(failed))
            if self._pad_down:
                lines.append(_("<b>{buttons}</b>: let go to use it.",
                               buttons=gamepads.short(self._pad_combo())))
            elif self._pads is not None and self._pads.count:
                if not self._pad_only:
                    lines.append(_("…or press a button on your gamepad."))
            elif self._pad_only:
                lines.append(_("No gamepad found yet. Connect one, or press a button to "
                               "wake it."))
            self.pads_note.setText("<br>".join(lines))
            self.pads_note.setVisible(bool(lines))
            self._refit()

        def _say(self, text: str):
            """Something else in the hint's place (a warning about the key pressed)."""
            self.hint.setText(text)
            self._refit()

        def _refit(self):
            """As tall as its words need now, in one go: taller or shorter."""
            if not self.isVisible():
                return
            # (from the words out: each box learns of the change only once the one in it has)
            for box in (self.hint.parentWidget(), self.frame):
                lay = box.layout() if box is not None else None
                if lay is not None:
                    lay.activate()
            root = self.layout()
            if root is not None:
                root.invalidate()
            fit.fit(self)   # (taller, or scrolling in a small window)
            need = fit.needed_height(self, self.width())
            if need < self.height():
                fit.shrink(self, need)

        def _on_pad(self, combo: str):
            if self.result_combo is None and self.isVisible():
                self.result_combo = combo
                self.accept()

        def _pad_combo(self) -> str:
            """One button, or the first held and the last pressed."""
            down = self._pad_down
            return gamepads.make(down[-1], down[0] if len(down) > 1 else "")

        def _on_button(self, button: str):
            if button not in gamepads.STICK and self.result_combo is None:
                self._pad_down.append(button)
                self._show_pads()

        def _on_button_up(self, button: str):
            if button in self._pad_down and self.result_combo is None and self.isVisible():
                self.result_combo = self._pad_combo()
                self.accept()

        def _stop_gamepads(self):
            pads = self._pads
            assert pads is not None   # only connected with one
            try:
                pads.pressed.disconnect(self._on_button)
                pads.released.disconnect(self._on_button_up)
                pads.pads_changed.disconnect(self._show_pads)
            except (RuntimeError, TypeError):
                pass
            pads.capture(False)

        def _stop_pads(self):
            midi = self._midi
            assert midi is not None   # only connected with one
            try:
                midi.pressed.disconnect(self._on_pad)
                midi.busy_changed.disconnect(self._show_pads)
                midi.failed_changed.disconnect(self._show_pads)
            except (RuntimeError, TypeError):
                pass
            midi.capture(False)

        def keyPressEvent(self, e):
            vk = e.nativeVirtualKey()
            if vk == 0x1B:            # Esc
                self.reject()
                return
            if self._pad_only or vk in winkeys.MODIFIER_VKS or not vk:
                return                # wait for the real key
            m = e.modifiers()
            mods = ((winkeys.MOD_CONTROL if m & Qt.KeyboardModifier.ControlModifier else 0)
                    | (winkeys.MOD_ALT if m & Qt.KeyboardModifier.AltModifier else 0)
                    | (winkeys.MOD_SHIFT if m & Qt.KeyboardModifier.ShiftModifier else 0)
                    | (winkeys.MOD_WIN if m & Qt.KeyboardModifier.MetaModifier else 0))
            typing = winkeys.is_typing_key(vk)
            if self._takes_keys and not mods and typing and self._warned_vk != vk:
                # a hotkey that takes its key (games don't get it) away from every other
                # program: warn once. Shared keys still reach the game, so no warning there
                self._warned_vk = vk
                key = pretty_key(winkeys.combo_name(0, vk))
                warn = theme.status("warn")
                self._say(_(
                    "<span style='color:{warn}'><b>{key}</b> on its own would stop working for "
                    "typing everywhere (chat, games, browser). Add Ctrl, Alt or Shift, or press "
                    "it again to use it anyway.</span>", warn=warn, key=key))
                return
            combo, why = winkeys.check(winkeys.combo_name(mods, vk))
            if why:   # a key Windows can't take as a hotkey: say so, keep listening
                self._say(f"<span style='color:{theme.status('warn')}'>{why}</span>")
                return
            self.result_combo = combo
            self.accept()

    return HotkeyDialog
