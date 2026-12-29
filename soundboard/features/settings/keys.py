"""Settings → Hotkeys and Overlay: every global hotkey and the in-game overlay."""
from __future__ import annotations

import html
import logging

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import (QBoxLayout, QCheckBox, QGridLayout,
                               QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
                               QWidget)
from shiboken6 import isValid as qt_valid

from soundboard.control.hotkeys import pads
from soundboard.i18n import _
from soundboard.sounds.config import NUMBER_CUSTOM, NUMBER_HOLDS
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.visuals import icons
from soundboard.features.sounds.overlays import overlay as ovl
from soundboard.features.sounds.overlays.overlaysettings import (place_name,
                                                                      screen_choices)
# the actions, how a combo reads and the key picker live in ui/kit/controls/hotkeypick.py (pads and
# menus use them without loading Settings); here for the page and older imports
from soundboard.ui.kit.controls.hotkeypick import (
    HOTKEY_ACTIONS, HOTKEY_GROUP_ICONS, HOTKEY_GROUPS,
                                          HotkeyDialog, pretty_key)
from soundboard.features.settings import Page, _button_row, goose
from soundboard.ui.kit.controls.cutcombo import CutCombo
from soundboard.ui.kit.controls.wrapbutton import WrapRadio
from soundboard.ui.kit.layout.layouts import take_out
from soundboard.ui.kit.wheelguard import no_wheel

log = logging.getLogger(__name__)

__all__ = ["HOTKEY_ACTIONS", "HOTKEY_GROUP_ICONS", "HOTKEY_GROUPS", "HotkeyDialog", "KeysPage",
           "pretty_key"]


class KeysPage(Page):
    """Settings → Hotkeys and Overlay: every global hotkey and the in-game overlay."""

    def _hotkeys(self):
        w, v = self._page()
        note = QLabel(_("Per-sound hotkeys: right-click a pad → Set hotkey. All hotkeys work "
                        "while you're in a game."))
        note.setObjectName("hint")
        note.setWordWrap(True)
        note.setContentsMargins(14, 0, 14, 0)   # in line with the cards' text
        v.addWidget(note)
        for (group, actions), icon in zip(HOTKEY_GROUPS, HOTKEY_GROUP_ICONS):
            card, cv = self._card(group, icon=icon)
            for attr, _action, label, desc in actions:
                x = self._hk_row(cv, attr, label, desc)[2]
                if attr == "overlay_pad_hotkey":
                    self.dlg.padwatch.only(x.parentWidget())
            # the Categories group: its keys and the per-category sets go together
            if any(a[0] == "next_cat_hotkey" for a in actions):
                scoped = QCheckBox(_("Use hotkeys per category"))
                scoped.setToolTip(_("One key can play a different sound in each category: switch "
                                    "category (its tab, or the keys above) and the same keys "
                                    "play that category's sounds. Sounds in no category always "
                                    "keep their keys."))
                scoped.setChecked(self.mw.cfg.scoped_hotkeys)
                scoped.toggled.connect(self.mw.hkctl.set_scoped_hotkeys)
                cv.addWidget(scoped)
                hint = QLabel(_("Sound hotkeys only work in the category showing. Switch "
                                "categories to use the same keys for different sounds."))
                hint.setObjectName("hint")
                hint.setWordWrap(True)
                cv.addWidget(hint)
            v.addWidget(card)
        v.addWidget(self._number_card())
        card, cv = self._card(_("Keys in games"),
                              _("With this on, a hotkey still does its normal job too: press F1 "
                                "in a game and the game gets F1 while your sound plays. Off: "
                                "only Onion Board gets the key, so a hotkey on W stops you "
                                "walking."), icon="gamepad", details=True)
        share = QCheckBox(_("Games get the key too"))
        share.setChecked(self.mw.cfg.hotkeys_share)
        share.toggled.connect(self.mw.hkctl.set_share_hotkeys)
        cv.addWidget(share)
        v.addWidget(card)
        card, cv = self._card(_("Hotkey sounds"),
                              _("Short beeps in your headphones (only you hear them) when a "
                                "hotkey does something you can't see in a game: switches "
                                "category (one beep per place along, a low one for All), turns "
                                "your mic, the voice changer or the hotkeys on (rising) or off "
                                "(falling), changes the volume, or records or saves a clip."),
                              icon="volume", details=True)
        cue = QCheckBox(_("Play hotkey beeps"))
        cue.setChecked(self.mw.cfg.cue_sounds)
        cue.toggled.connect(lambda b: self.mw.set_option("cue_sounds", b))
        cv.addWidget(cue)
        v.addWidget(card)
        v.addStretch(1)
        self._refresh_hk()
        return w

    def _number_card(self) -> QWidget:
        """Play by number: on or off, the key to hold, and what's in its way."""
        numbers, held = self.mw.hkctl.numbers, self.mw.cfg.number_keys
        card, cv = self._card(_("Play by number"),
                              _("Hold the key, type a sound's number and let go: 5 then 6 plays "
                                "sound #56. A sound's number is its place in the category that's "
                                "open (or always in All). It shows on every card and in the "
                                "overlay. Use the number keys above the letters (with "
                                "Ctrl, the number pad works too)."),
                              icon="keyboard", details=True)
        goose.watch(card)
        on = QCheckBox(_("Play sounds by typing their number"))
        on.setChecked(bool(held))
        cv.addWidget(on)
        row = QWidget()
        from soundboard.ui.kit.panels.panel import Flow   # (it imports this module)
        line = Flow(row, gap=12)   # (narrow: the key of your own goes under the rest)
        label = QLabel(_("Key to hold"))
        pick = CutCombo(whole_names=True)
        pick.setAccessibleName(label.text())
        for mods in NUMBER_HOLDS:
            pick.addItem(pretty_key(mods), mods)
        pick.addItem(_("Custom key"), NUMBER_CUSTOM)
        pick.setCurrentIndex(max(0, pick.findData(held)))
        no_wheel(pick)
        own = self.own_number_key = QPushButton()   # the key of your own, once that's picked
        own.setObjectName("hkbtn")
        own.setAccessibleName(_("{label} hotkey", label=label.text()))
        line.addWidget(label)
        line.addWidget(pick)
        line.addWidget(own)
        row.setEnabled(bool(held))   # (always shown, so it's clear there is a key to pick)
        cv.addWidget(row)
        row2 = QWidget()
        line = QHBoxLayout(row2)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(12)
        label = QLabel(_("Number the sounds in"))
        where = CutCombo(whole_names=True)
        where.setAccessibleName(label.text())
        where.addItem(_("The open category"), False)
        where.addItem(_("Always All"), True)
        where.setCurrentIndex(where.findData(self.mw.cfg.number_all))
        where.currentIndexChanged.connect(lambda __: numbers.set_all(where.currentData()))
        no_wheel(where)
        line.addWidget(label)
        line.addWidget(where)
        line.addStretch(1)
        row2.setEnabled(bool(held))
        cv.addWidget(row2)
        shows = QCheckBox(_("Show matching sounds while I type"))
        shows.setToolTip(_("A small list on top of your game: type 15 and it shows #15, #150, "
                           "#151 and so on, for when you forgot the last digit. It opens where "
                           "your overlay does."))
        shows.setChecked(self.mw.cfg.number_list)
        shows.toggled.connect(numbers.set_list)
        first = QCheckBox(_("My hotkeys come first"))
        first.setToolTip(_("For a key that's both, like Alt+5 on a sound while Alt is the key "
                           "to hold. On: your hotkey plays. Off: it types a 5."))
        first.setChecked(self.mw.cfg.number_hotkeys_first)
        for box in (shows, first):
            box.setEnabled(bool(held))
            cv.addWidget(box)
        self.clash = QLabel()
        self.clash.setObjectName("numberclash")
        self.clash.setWordWrap(True)
        cv.addWidget(self.clash)

        def capture():
            d = HotkeyDialog(self.mw.hotkeys, self.dlg)
            if d.exec() and d.result_combo:
                numbers.set_own_key(d.result_combo)
            else:
                self.mw.hkctl.register_hotkeys()   # the capture paused them
            self._refresh_hk()   # (it may have been another hotkey's)
        own.clicked.connect(capture)

        def picked(*__):
            changed()
            if pick.currentData() == NUMBER_CUSTOM and not self.mw.cfg.number_hotkey:
                capture()

        def changed(*__):
            row.setEnabled(on.isChecked())
            for part in (row2, shows, first):
                part.setEnabled(on.isChecked())
            numbers.set_held(pick.currentData() if on.isChecked() else "")
            self._number_clash()
        def swapped(hotkeys: bool):
            numbers.set_hotkeys_first(hotkeys)
            self._number_clash()
        first.toggled.connect(swapped)
        on.toggled.connect(changed)
        pick.currentIndexChanged.connect(picked)
        self._number_clash()
        return card

    def _number_clash(self):
        """The hotkeys on a digit's key, and which of the two works, under the choice."""
        says = getattr(self, "clash", None)
        if says is None or not qt_valid(says):
            return
        self.own_number_key.setText(pretty_key(self.mw.cfg.number_hotkey) or _("Click to set"))
        self.own_number_key.setVisible(self.mw.cfg.number_keys == NUMBER_CUSTOM)
        cfg, keys = self.mw.cfg, self.mw.hkctl.numbers.clashes()
        if not cfg.number_hotkeys_first and any(k != cfg.stop_hotkey for k in keys):
            says.setText(_("<span style='color:{status}'>Off while you play by number: {keys}. "
                           "Those keys type digits now.</span>", status=theme.status("warn"),
                           keys=html.escape(", ".join(pretty_key(k) for k in keys
                                                      if k != cfg.stop_hotkey))))
            says.setVisible(True)
            return
        says.setText(_("<span style='color:{status}'>Already a hotkey: {keys}. That comes first, "
                       "so numbers with that digit won't work. Change the hotkey, or hold "
                       "another key here.</span>", status=theme.status("warn"),
                       keys=html.escape(", ".join(map(pretty_key, keys)))) if keys else "")
        says.setVisible(bool(keys))

    def _hk_row(self, lay, attr, label, desc) -> tuple[QLabel, QPushButton, QPushButton]:
        """An app-wide hotkey's row: its label, the button with its key and the one that
        clears it."""
        holder, t, b, x = self._key_row(label, desc, lambda: self._capture(attr),
                                     lambda: self._set_hk(attr, ""))
        lay.addWidget(holder)
        self.dlg.hk_buttons.setdefault(attr, []).append(b)
        return t, b, x

    @staticmethod
    def _key_row(label, desc, capture, clear
                 ) -> tuple[QWidget, QLabel, QPushButton, QPushButton]:
        holder = _HotkeyRow()
        row = holder.row
        text = QVBoxLayout()
        text.setSpacing(0)
        t = QLabel(label)
        t.setTextFormat(Qt.TextFormat.PlainText)   # (a view's name is typed by hand)
        t.setStyleSheet("font-weight:600;")
        t.setWordWrap(True)
        text.addWidget(t)
        if desc:
            d = QLabel(desc)
            d.setObjectName("hint")
            d.setWordWrap(True)
            text.addWidget(d)
        row.addLayout(text, 1)
        b = QPushButton()
        b.setObjectName("hkbtn")
        b.clicked.connect(lambda: capture())
        # each row's buttons say which hotkey they're for (a screen reader read every
        # row as "Click to set" and "Clear")
        b.setAccessibleName(_("{label} hotkey", label=label))
        keys = QHBoxLayout()   # the key and its ✕: beside the words, or under them narrow
        keys.setSpacing(8)
        keys.addWidget(b)
        x = QPushButton()
        x.setObjectName("small")
        icons.close_button(x, 24)
        x.setAccessibleName(_("Clear the {label} hotkey", label=label))
        x.clicked.connect(lambda: clear())
        keys.addWidget(x)
        keys.setAlignment(Qt.AlignmentFlag.AlignLeft)
        row.addLayout(keys)
        return holder, t, b, x

    def _refresh_hk(self):
        for attr, buttons in self.dlg.hk_buttons.items():
            on = self.mw.overlay.s if attr in self.PAD_KEYS else self.mw.cfg
            combo = getattr(on, attr)
            for b in buttons:
                # (in the Gamepad card each row would say "Gamepad …")
                b.setText((pads.short(combo) if "pad_" in attr and pads.is_pad(combo)
                           else pretty_key(combo)) or _("Click to set"))
        for views in (getattr(self.dlg, "ov_views", None), getattr(self.dlg, "pad_views", None)):
            if views is not None and qt_valid(views):   # (it can have been one of theirs)
                views.refresh()
        self._number_clash()
        self.dlg.padwatch.set_changed()
        for attr, x in self.dlg.pad_resets.items():
            s = self.mw.overlay.s
            x.setVisible(getattr(s, attr) != getattr(type(s), attr))

    def _capture(self, attr):
        d = HotkeyDialog(self.mw.hotkeys, self.dlg,
                         gamepad_only=attr in ("overlay_pad_hotkey", *self.PAD_KEYS))
        if d.exec() and d.result_combo:
            self._set_hk(attr, d.result_combo)
        else:
            self.mw.hkctl.register_hotkeys()   # capture paused them

    # the overlay's own gamepad buttons: in its settings, not among the hotkeys
    PAD_KEYS = ("pad_play", "pad_close")

    def _set_hk(self, attr, combo):
        if attr in self.PAD_KEYS:
            s = self.mw.overlay.s
            other = next(a for a in self.PAD_KEYS if a != attr)
            d = s.to_dict()
            d[attr] = combo or getattr(type(s), attr)
            if d[attr] == d[other]:   # the two swap, rather than one going without
                d[other] = getattr(s, attr)
            self._ov_save(d)
            self.mw.hkctl.register_hotkeys()   # the capture paused them
        else:
            self.mw.hkctl.set_global_hotkey(attr, combo)
        self._refresh_hk()

    def _overlay(self):
        """The in-game overlay: how it opens, which keys pick, how it looks."""
        w, v = self._page()
        s = self.mw.overlay.s
        card, cv = self._card(_("Overlay builder"),
                              _("How the overlay shows this preset in a game")
                              + " (1 × 1 – 10 × 10)",
                              icon="apps",
                              details=True)
        from soundboard.features.sounds.overlays.presetedit import PresetsCard
        self.dlg.ov_presets = PresetsCard(self.mw.overlay, self._ov_save,
                                          edit=self._edit_overlay)
        cv.addWidget(self.dlg.ov_presets)
        self.dlg.padwatch.changed.connect(self.dlg.ov_presets.refresh)
        v.addWidget(card)

        card, cv = self._card(_("Hotkeys"),
                              _("Press the hotkey in a game and your sounds appear on top of it. "
                                "The game keeps your keyboard and mouse, and the overlay's keys "
                                "go back to the game the moment it closes."), icon="keyboard",
                              details=True)
        self.main_key = self._hk_row(cv, "overlay_hotkey", _("Overlay hotkey"), "")

        def view_row(name, capture, clear):
            holder, __, button, __ = self._key_row(name, "", capture, clear)
            return holder, button
        from soundboard.features.sounds.overlays.viewkeys import ViewKeys
        self.dlg.ov_views = ViewKeys(self.mw, self.dlg, view_row, self._refresh_hk,
                                     under=self._tap_or_hold())
        cv.addWidget(self.dlg.ov_views)
        picks = QLabel(_("Pick sounds"))
        self.key_choice = self._ov_combo("keys", ovl.KEY_CHOICES, s.keys, _("Pick sounds"))
        # on their own line, not in the choice: there they were cut off with "…"
        self.key_extras = QLabel()
        self.key_extras.setObjectName("hint")
        self.key_extras.setWordWrap(True)
        label = QLabel(_("Auto-hide after"))
        auto = self._ov_combo("autohide", ovl.AUTOHIDE, s.autohide, label.text())
        auto.setMinimumWidth(0)
        # shown (so styled) before the page is filled: its width stayed at six letters
        auto.setProperty("fitwords", True)
        cv.addWidget(_PickRows(picks, self.key_choice, self.key_extras, label, auto))
        after = QCheckBox(_("Hide after picking a sound"))
        after.setChecked(s.close_after_play)
        after.toggled.connect(lambda b: self._ov_set("close_after_play", b))
        cv.addWidget(after)
        self.dlg.ov_toggle_only = (after, auto, label)
        keys_card = card

        test = QPushButton(_("Open overlay"))
        test.setToolTip(_("Opens it now, the same as the hotkey: pick a sound with its keys or a "
                          "click. Esc, this button or the hotkey closes it"))
        icons.set_icon(test, "gamepad", size=16)
        test.clicked.connect(lambda: self.mw.overlay.open_by_click())
        card, cv = self._card(_("Position"), icon="apps")
        self.dlg.ov_place, self.dlg.ov_monitor = QLabel(), QLabel()   # where it opens now
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        for i, (name, says) in enumerate(((_("Monitor"), self.dlg.ov_monitor),
                                          (_("Position"), self.dlg.ov_place))):
            grid.addWidget(QLabel(name), i, 0, Qt.AlignmentFlag.AlignTop)
            says.setWordWrap(True)
            says.setTextFormat(Qt.TextFormat.PlainText)
            says.setStyleSheet("font-weight:600;")
            grid.addWidget(says, i, 1)
        grid.setColumnStretch(1, 1)
        cv.addLayout(grid)
        drag = QLabel(_("Drag the overlay to where it should open. It stays exactly there."))
        drag.setWordWrap(True)
        drag.setObjectName("hint")
        cv.addWidget(drag)
        move = self.dlg.ov_move = QPushButton(_("Change position"))
        icons.set_icon(move, "expand", size=16)
        move.clicked.connect(lambda: self._edit_overlay("place"))
        row = _button_row()
        row.addWidget(move)
        row.addWidget(test)
        cv.addLayout(row)
        # a drag in a game, or the editor, changes what this page says
        self.mw.overlay.listeners.append(self._ov_changed)
        self.dlg.destroyed.connect(lambda *__: self._ov_forget())
        self.dlg.finished.connect(lambda *__: self._ov_forget())
        w.pair(v, keys_card, card)

        card, cv = self._card(_("Gamepad"),
                              _("Works with Xbox, PlayStation, Switch and most other "
                                "controllers, by cable or Bluetooth. Move with the D-pad or the "
                                "left stick. Any hotkey in Onion Board can be a gamepad button "
                                "too."), icon="gamepad",
                              details=True)
        self.main_pad = self._hk_row(cv, "overlay_pad_hotkey", _("Open the overlay"), "")
        self.dlg.pad_views = ViewKeys(self.mw, self.dlg, view_row, self._refresh_hk, pad=True)
        cv.addWidget(self.dlg.pad_views)
        self.dlg.pad_resets = {}   # these two always have a button: ↻ puts back A or B
        for attr, label in (("pad_play", _("Play the outlined tile")),
                            ("pad_close", _("Close the overlay"))):
            x = self.dlg.pad_resets[attr] = self._hk_row(cv, attr, label, "")[2]
            icons.set_icon(x, "reload", "accent", size=14)
            name = label + " · " + _("Default")
            x.setToolTip(name)
            x.setAccessibleName(name)
            keep = x.sizePolicy()   # hidden, it keeps its room: nothing moves
            keep.setRetainSizeWhenHidden(True)
            x.setSizePolicy(keep)
        heads_up = QLabel(_("Your game gets these buttons too, so a pair like View + RB is "
                            "the safest: hold one and press the other."))
        heads_up.setObjectName("hint")
        heads_up.setWordWrap(True)
        cv.addWidget(heads_up)
        v.addWidget(card)
        card.setProperty("search_words", self.dlg.padwatch.names())
        self.dlg.padwatch.only(card)

        note = QLabel(_("Use borderless or windowed mode to see the overlay in games."))
        note.setObjectName("hint")
        note.setWordWrap(True)
        note.setContentsMargins(14, 0, 14, 0)   # in line with the cards' text
        v.addWidget(note)
        v.addStretch(1)
        self._ov_sync()
        self._refresh_hk()   # its hotkey button's text (this page is built after Hotkeys)
        return w

    def _tap_or_hold(self) -> QWidget:
        """Tap the hotkey or hold it, right under the hotkeys it's for (every view's)."""
        box = QWidget()
        box.setAccessibleName(_("Open it"))
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.dlg.ov_modes = {}
        for mode, words in ovl.MODES:
            r = self.dlg.ov_modes[mode] = WrapRadio(words)
            r.setChecked(mode == self.mw.overlay.s.mode)
            r.toggled.connect(lambda on, m=mode: on and self._ov_set("mode", m))
            v.addWidget(r)
        return box

    def _edit_overlay(self, tab: str = "layout"):
        from soundboard.features.sounds.overlays.overlayeditor import open_editor
        open_editor(self.mw, tab)

    def _ov_combo(self, key, choices, current, name):
        cb = CutCombo(whole_names=True)
        cb.setMinimumWidth(120)   # (a narrow window: cut with "…", not at the card's edge)
        cb.setAccessibleName(name)   # what its card or label says, for a screen reader
        for value, label in choices:
            cb.addItem(label, value)
        cb.setCurrentIndex(max(0, cb.findData(current)))
        cb.currentIndexChanged.connect(lambda i: self._ov_set(key, cb.itemData(i)))
        no_wheel(cb)
        return cb

    def _ov_set(self, key, value):
        d = self.mw.overlay.s.to_dict()
        d[key] = value
        self._ov_save(d)

    def _ov_save(self, d: dict):
        self.mw.overlay.apply(d)
        self.mw.set_option("overlay", self.mw.overlay.s.to_dict())
        self._ov_sync()

    def _ov_changed(self):
        """The overlay was dragged, switched preset in a game, or changed in its editor."""
        if qt_valid(self.dlg):
            self._ov_sync()
            self._refresh_hk()

    def _ov_forget(self):
        try:
            self.mw.overlay.listeners.remove(self._ov_changed)
        except ValueError:
            pass

    def _ov_sync(self):
        s = self.mw.overlay.s
        if s.mode in (modes := getattr(self.dlg, "ov_modes", {})):
            modes[s.mode].setChecked(True)
        for wdg in getattr(self.dlg, "ov_toggle_only", ()):
            wdg.setVisible(s.mode == "toggle")   # hold mode: letting go hides
        presets = getattr(self.dlg, "ov_presets", None)
        if presets is not None and qt_valid(presets):
            # Paging and category shortcuts only exist while following Sounds.
            self.key_extras.setText(ovl.KEY_EXTRAS.get(s.keys, ""))
            self.key_extras.setVisible(not self.mw.overlay.preset())
            presets.refresh()
            self.dlg.ov_views.refresh()
            self.dlg.pad_views.refresh()
            for (label, button, clear), alone in ((self.main_key, _("Overlay hotkey")),
                                                  (self.main_pad, _("Open the overlay"))):
                name = _("Main view") if s.views else alone   # one of several then
                label.setText(name)
                button.setAccessibleName(_("{label} hotkey", label=name))
                clear.setAccessibleName(_("Clear the {label} hotkey", label=name))
            self.dlg.ov_place.setText(place_name(s))
            self.dlg.ov_monitor.setText(dict(screen_choices(s.monitor))[s.monitor])


class _PickRows(QWidget):
    """Which keys pick and when it hides, each choice beside its words, or under them when
    the two don't fit side by side (it was cut off with "…", or wider than the page)."""

    def __init__(self, picks: QLabel, choice: CutCombo, extras: QLabel, label: QLabel,
                 auto: CutCombo):
        super().__init__()
        self.words, self.choice, self.extras, self.auto = (picks, label), choice, extras, auto
        self.under: tuple[bool, bool] | None = None   # (the keys' choice, the hiding one)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(8)   # the card's own
        self.grid.setColumnStretch(1, 1)
        self._place((False, False))

    def _place(self, under: tuple[bool, bool]):
        if self.under == under:   # (only when it changes: no resize loop)
            return
        self.under = under
        for w in (*self.words, self.choice, self.extras, self.auto):
            if (i := self.grid.indexOf(w)) >= 0:
                take_out(self.grid, i)
        left = Qt.AlignmentFlag.AlignLeft
        for row, words, choice, below in ((0, self.words[0], self.choice, under[0]),
                                          (3, self.words[1], self.auto, under[1])):
            if below:
                self.grid.addWidget(words, row, 0, 1, 2)
                self.grid.addWidget(choice, row + 1, 0, 1, 2, left)
            else:
                self.grid.addWidget(words, row, 0)
                self.grid.addWidget(choice, row, 1, left)
        col = 0 if under[0] else 1
        self.grid.addWidget(self.extras, 2, col, 1, 2 - col)

    def _fit(self):
        try:
            words = max(w.fontMetrics().horizontalAdvance(w.text()) for w in self.words) + 2
            room = self.width() - words - self.grid.horizontalSpacing()
            under = (self.choice.sizeHint().width() > room, self.auto.sizeHint().width() > room)
            self._place(under)
            first = 0 if all(under) else words   # (beside its choice, a label is on one line)
            if self.grid.columnMinimumWidth(0) != first:
                self.grid.setColumnMinimumWidth(0, first)
        except Exception:  # noqa: BLE001 - never raise from a Qt override
            log.exception("overlay keys: fit")

    def minimumSizeHint(self) -> QSize:   # noqa: N802 - Qt
        # what it needs with the choices under their words, even while they're beside
        # them: or it could never get narrow enough to move them
        height = super().minimumSizeHint().height()
        return QSize(max((w.minimumSizeHint().width() for w in
                          (*self.words, self.choice, self.extras, self.auto)
                          if not w.isHidden()), default=0), height)

    def resizeEvent(self, e):   # noqa: N802 - Qt
        super().resizeEvent(e)
        self._fit()

    def event(self, e):
        done = super().event(e)
        if e.type() == QEvent.Type.LayoutRequest:
            self._fit()   # a wider font: the same width may not do
        return done


class _HotkeyRow(QWidget):
    """One hotkey's row: its name and what it does, then its key and ✕ beside them, or
    under them in a narrow window (beside, the words got a word a line)."""

    NARROW = 420   # px: under this the key goes under the words

    def __init__(self):
        super().__init__()
        self.row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(16)

    def resizeEvent(self, e):   # noqa: N802 - Qt
        super().resizeEvent(e)
        try:
            way = (QBoxLayout.Direction.TopToBottom if self.width() < self.NARROW
                   else QBoxLayout.Direction.LeftToRight)
            if self.row.direction() != way:   # (only when it changes: no resize loop)
                self.row.setDirection(way)
                # beside: a clear gap from the words; under: just below them
                self.row.setSpacing(6 if way == QBoxLayout.Direction.TopToBottom else 16)
        except Exception:  # noqa: BLE001 - never raise from a Qt override
            log.exception("hotkey row: resize")
