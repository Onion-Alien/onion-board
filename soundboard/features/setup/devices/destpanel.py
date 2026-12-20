"""Who's listening (on the Setup tab, and in Settings -> Audio): the simple modes
(Game, Voice chat, Clean, Advanced: soundboard.mic.profiles) that pick the destination
mode shaping the sounds bus for the voice chat on the other end
(soundboard.mic.destination), Advanced's full picker, and an editor for custom modes
(describe any other codec by the same knobs)."""
from __future__ import annotations

import html

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QBoxLayout, QButtonGroup, QCheckBox, QComboBox,
                               QDialog,
                               QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QListWidgetItem, QMenu, QPushButton, QSlider, QVBoxLayout,
                               QWidget)

from soundboard.mic import destination, profiles, voicesdk
from soundboard.mic.destination import CEILINGS, LOWCUTS, Dest
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.kit.panels.panel import (EmptyList, Flow, UndoBar, hint_label, icon_button,
                                     info_button)
from soundboard.ui.kit.dialogs.modalframe import InfoCard
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.features.setup.wizard.wizardkit import framed
from soundboard.ui.kit.controls.wrapbutton import WrapCheck, WrapLabel
from soundboard.i18n import _


def describe(d: Dest) -> str:
    """One line of what a mode does, for the label under the picker."""
    if not d.active:
        return d.about
    parts = []
    if d.mono:
        parts.append(_("mono"))
    if d.bass > 0:
        parts.append(_("sub-bass harmonics {percent}%", percent=round(d.bass * 100)))
    if d.lowcut:
        parts.append(_("sub-bass under {hz} Hz swapped for level", hz=d.lowcut))
    if d.comp > 0:
        parts.append(_("compressor {percent}%", percent=round(d.comp * 100)))
    if d.ceiling:
        parts.append(_("cut above {khz} kHz", khz=d.ceiling // 1000))
    what = " · ".join(parts)
    return f"{d.about}  ({what})" if d.about else what


DUCK_LABELS = ((_("Off"), 0.0), (_("A little (-6 dB)"), -6.0), (_("Half (-12 dB)"), -12.0),
               (_("A lot (-20 dB)"), -20.0))


def apply_send(cfg, engine):
    """Push the config's send options (mono, ducking, the mic gate, levelling your
    voice) onto the engine."""
    engine.send_mono = bool(cfg.send_mono)
    engine.voice_level = bool(cfg.voice_level)
    engine.duck_db = min(0.0, float(cfg.duck_db))
    engine.mic_gate = bool(cfg.mic_gate)


def ceiling_label(hz: int) -> str:
    return _("No cut (full band)") if not hz else _("Cut above {khz} kHz", khz=hz // 1000)


def lowcut_label(hz: int) -> str:
    return (_("Keep it (no cut)") if not hz
            else _("Cut under {hz} Hz, give the level back", hz=hz))


def _dest_cfg(mw) -> dict:
    d = mw.cfg.dest
    if not isinstance(d, dict):
        d = mw.cfg.dest = {}
    return d


def mode_tip(p: profiles.Profile) -> str:
    """A simple mode's tooltip: who it's for, then what it does."""
    return f"<b>{p.name}</b>: {html.escape(p.blurb)}<br><br>{html.escape(p.about)}"


def set_simple(mw, key: str) -> profiles.Profile:
    """Switch to simple mode `key`: picks its shaping from what's seen, applies, saves."""
    d = _dest_cfg(mw)
    mw.mode_why = profiles.pick(d, key, getattr(mw, "voice_hints", ()))
    destination.apply(mw.cfg, mw.engine)
    mw._save_later()
    _refresh_views(mw)
    return profiles.BY_KEY[key]


def set_exact(mw, mode_key: str):
    """One destination mode by name (the remote's ?set=, Advanced's picker): Off is
    Clean, anything else is Advanced with that mode, so nothing switches it."""
    d = _dest_cfg(mw)
    d["mode"] = mode_key
    d["simple"] = profiles.CLEAN.key if mode_key == "off" else profiles.ADVANCED.key
    mw.mode_why = ""
    destination.apply(mw.cfg, mw.engine)
    mw._save_later()
    _refresh_views(mw)


def _refresh_views(mw):
    for name in ("mode_btn", "dest_panel"):
        w = getattr(mw, name, None)
        if w is not None and hasattr(w, "refresh"):
            w.refresh()


class ModesHelp(InfoCard):
    """What do these do?: every simple mode in plain words, and what it's doing now.
    A pop-up card (kit/modalframe.py) over the board: a click outside, Escape, the ✕ or
    Got it shuts it. Placed by `place` (beside what opened it, else over the window)."""

    def __init__(self, mw, parent=None):
        super().__init__(
            _("Sound modes: what each one does"),
            _("<b>Right now:</b> {explain}", explain=html.escape(
                profiles.explain(_dest_cfg(mw), getattr(mw, "mode_why", "")))),
            points=[(MODE_ICONS[p.key], p.name, p.about) for p in profiles.PROFILES],
            text=profiles.shared(), width=520, parent=parent or mw)
        self.subtitle.setTextFormat(Qt.TextFormat.RichText)   # (its "Right now:" is bold)
        self.body.setObjectName("hint")
        fit.watch(self)

    def place(self, anchor: QWidget | None = None):
        """Under `anchor` (the ⓘ), kept inside the window and on its screen; with none,
        over the window's middle."""
        from PySide6.QtCore import QPoint
        self.fit_height()
        owner = anchor if anchor is not None else self.parentWidget()
        room = fit.screen_room(owner if owner is not None else self)
        if anchor is not None:
            at = anchor.mapToGlobal(QPoint(0, anchor.height() + 4)) - self.panel_offset
        elif owner is not None:
            mid = owner.window().geometry().center()
            at = QPoint(mid.x() - self.width() // 2, mid.y() - self.height() // 2)
        else:
            at = room.center() - QPoint(self.width() // 2, self.height() // 2)
        self.place_at(at.x(), at.y())


LIST_ROW_H = 36   # a custom mode's row in its list, px (Recently deleted's ROW_H)

MODE_ICONS = {"game": "gamepad", "voice": "headphones", "clean": "wave",
              "advanced": "sliders"}


class ModeButton(QPushButton):
    """Who's listening as one icon on the tab rail, beside Live (it was a dropdown on
    the Sounds tab's top bar, though it shapes what's sent from every tab): the mode
    in use as its icon; a click lists the simple modes, each one's tip saying what it
    does, and What do these do?. The same setting as DestPanel's buttons."""

    def __init__(self, mw):
        super().__init__()
        self.mw = mw
        self.setObjectName("modebtn")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.menu_ = QMenu(self)
        self.menu_.setToolTipsVisible(True)
        self.menu_.aboutToShow.connect(self.refresh)   # changed elsewhere meanwhile
        self.clicked.connect(self._pop)
        sig = getattr(mw, "voice_engine", None)
        if sig is not None:
            sig.connect(lambda _key: self.refresh())   # a simple mode picked new shaping
        self.refresh()

    def currentData(self) -> str:
        return profiles.current(_dest_cfg(self.mw)).key

    def refresh(self):
        from soundboard.ui.kit.visuals import icons
        from soundboard.ui.rail import sidebar
        d = _dest_cfg(self.mw)
        p = profiles.current(d)
        self.menu_.clear()
        for q in profiles.PROFILES:
            label = q.name
            if q is profiles.ADVANCED:
                label = (_("Advanced: {label}", label=destination.resolve(d).name)
                         if p is q else _("Advanced"))
            # the one in use: its icon in the highlight colour and its name in bold (a
            # tick doesn't show beside an icon)
            a = self.menu_.addAction(
                icons.icon(MODE_ICONS[q.key], "live_text" if q is p else None), label)
            a.setCheckable(True)
            a.setChecked(q is p)
            if q is p:
                f = a.font()
                f.setBold(True)
                a.setFont(f)
            a.setToolTip(mode_tip(q))
            a.triggered.connect(lambda _c=False, k=q.key: self.pick(k))
        self.menu_.addSeparator()
        self.menu_.addAction(icons.icon("info"), _("What do these do?"), self._help)
        icons.set_icon(self, MODE_ICONS[p.key], size=sidebar.ICON, gap=False)
        name = (_("Advanced: {label}", label=destination.resolve(d).name)
                if p is profiles.ADVANCED else p.name)
        who = _("Who's listening")
        sidebar.put(self, name, f"{who}: {name}", _(
            "Who's listening: {explain}<br><br>Hover a mode in the list to see what it does. "
            "More in Settings → Audio → Who's listening.",
            explain=html.escape(profiles.explain(d, getattr(self.mw, 'mode_why', '')))))

    def _help(self):
        dlg = ModesHelp(self.mw)
        dlg.place(self)
        dlg.exec()

    def _pop(self):
        """Beside the button, on the rail's outer side (as + More tabs opens)."""
        from PySide6.QtCore import QPoint
        self.menu_.adjustSize()
        at = self.mapToGlobal(QPoint(0, 0))
        x = (at.x() - 8 - self.menu_.width() if self.isRightToLeft()
             else at.x() + self.width() + 8)
        room = fit.screen_room(self)
        self.menu_.popup(QPoint(max(room.left(), min(x, room.right() + 1 - self.menu_.width())),
                                max(room.top(), min(at.y() + self.height() - self.menu_.height(),
                                                    room.bottom() + 1 - self.menu_.height()))))

    def pick(self, key: str):
        if key not in profiles.BY_KEY:
            return
        set_simple(self.mw, key)
        if key == profiles.ADVANCED.key:   # its knobs live in Settings
            QTimer.singleShot(0, lambda: self.mw.setctl.open_audio("listening"))


class DestPanel(QWidget):
    """The simple modes as buttons, what the picked one is doing, a "What do these
    do?" box, Advanced's full picker (shown in Advanced only) and the send options.
    Applies to the engine and saves through the main window straight away. `wrap`: its
    rows may go onto two lines (Settings); on Setup their width decides when the two
    columns stack (FitControl._setup_need)."""

    def __init__(self, mw, wrap: bool = False):
        super().__init__()
        self.mw = mw
        check = WrapCheck if wrap else QCheckBox
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        row = Flow(gap=4)   # wraps in a narrow window instead of widening it
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        for p in profiles.PROFILES:
            b = QPushButton(p.name)
            b.setCheckable(True)
            # each mode's picture (the sidebar's mode button uses the same); white on
            # the picked one, like its words
            icons.set_icon(b, MODE_ICONS[p.key], "text", "on_accent", size=16)
            b.setToolTip(mode_tip(p))
            b.setAccessibleName(_("{label} mode", label=p.name))
            b.setAccessibleDescription(p.blurb)
            self.group.addButton(b)
            self.buttons[p.key] = b
            row.addWidget(b)
        # the explanation behind an ⓘ beside the card's heading (it was a four-word
        # button on its own line under the modes): the card puts `help_btn` there
        self.help_btn = info_button(_("What do these do?"))
        self.help_btn.setAccessibleDescription(
            _("Every mode in plain words, and what it's doing right now"))
        self.help_btn.clicked.connect(self.show_help)
        v.addLayout(row)
        # the card's own gap (12) under the modes: at the rows' 6 the mode's line sat
        # flush against the buttons
        v.addSpacing(6)
        self.now = hint_label("")
        v.addWidget(self.now)
        # a hint that something else is in use: Discord listening while in Game, say,
        # or (Advanced) the game in front ships a voice engine we know
        self.suggest = QWidget()
        sr = QVBoxLayout(self.suggest)   # stacked: side by side it widened the Setup tab
        sr.setContentsMargins(0, 0, 0, 0)
        sr.setSpacing(4)
        self.suggest_text = hint_label("")
        sr.addWidget(self.suggest_text)
        self.suggest_btn = QPushButton(_("Use it"))
        self.suggest_btn.setToolTip(_("Switch to the mode that suits what's listening"))
        self.suggest_btn.setObjectName("small")
        self.suggest_btn.clicked.connect(self._use_suggestion)
        sr.addWidget(self.suggest_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.suggest.hide()
        v.addWidget(self.suggest)

        # Advanced: every mode by name, custom modes, switching between all of them
        self.advanced = QWidget()
        av = QVBoxLayout(self.advanced)
        av.setContentsMargins(0, 0, 0, 0)
        av.setSpacing(6)
        arow = QHBoxLayout()
        self.combo = QComboBox()
        no_wheel(self.combo)
        arow.addWidget(self.combo)
        custom = QPushButton(_("Custom modes"))
        custom.setToolTip(_("Describe another codec or service by what it does to the sound"))
        custom.clicked.connect(self.edit_custom)
        arow.addWidget(custom)
        arow.addStretch(1)
        av.addLayout(arow)
        self.desc = hint_label("")
        av.addWidget(self.desc)
        self.chk_auto = check(_("Pick the mode by itself"))
        self.chk_auto.setToolTip(
            _("When Discord, TeamSpeak, Mumble or a game with a known voice chat is listening to "
              "your mic (or the cable), use its mode without asking. With nothing listening, the "
              "mode stays as it is."))
        av.addWidget(self.chk_auto)
        v.addWidget(self.advanced)
        sig = getattr(mw, "voice_engine", None)
        if sig is not None:
            sig.connect(self._on_voice_engine)   # a bound slot: gone with the panel
        # the send stage (soundboard.audio.sendfx), whatever the mode
        self.chk_mono = check(_("Send in mono (recommended)"))
        self.chk_mono.setToolTip(
            _("Every voice chat sends one channel. Onion Board makes it, smarter than Discord or "
              "a game would: wide stereo sounds and phasey bass don't cancel out"))
        v.addWidget(self.chk_mono)
        self.chk_level = check(_("Keep my voice at one volume"))
        self.chk_level.setToolTip(
            _("Evens out your voice, loud or quiet, so friends don't have to keep turning you "
              "up and down. Your voice chat's own automatic volume can then stay off: it "
              "cuts up your sounds."))
        v.addWidget(self.chk_level)
        # the label on one line while it fits (a plain wrapping one went onto two with
        # room to spare); in a narrow window the choice goes under it, then it wraps
        duck_row = QWidget()
        duck = Flow(duck_row, gap=8)
        duck_lbl = (WrapLabel if wrap else QLabel)(_("While I talk, lower my sounds:"))
        duck.addWidget(duck_lbl)
        self.cb_duck = QComboBox()
        no_wheel(self.cb_duck)
        for label, db in DUCK_LABELS:
            self.cb_duck.addItem(label, db)
        self.cb_duck.setToolTip(_("Turns your sounds down while the mic hears you, so your voice "
                                  "isn't buried under a song"))
        duck.addWidget(self.cb_duck)
        v.addWidget(duck_row)
        self.chk_gate = check(_("Mute my mic while a sound plays"))
        self.chk_gate.setToolTip(_("Others hear only the sound, clean, and your mic comes back "
                                   "the moment it ends. Handy with a noisy room or keyboard."))
        v.addWidget(self.chk_gate)
        self.refresh()
        self.group.buttonClicked.connect(self._simple_clicked)
        self.combo.currentIndexChanged.connect(self._picked)
        self.chk_auto.toggled.connect(self._auto_changed)
        self.chk_mono.toggled.connect(self._send_changed)
        self.chk_level.toggled.connect(self._send_changed)
        self.cb_duck.currentIndexChanged.connect(self._send_changed)
        self.chk_gate.toggled.connect(self._send_changed)

    def _cfg(self) -> dict:
        return _dest_cfg(self.mw)

    def refresh(self):
        cfg = self._cfg()
        p = profiles.current(cfg)
        self.buttons[p.key].setChecked(True)
        current = destination.resolve(cfg).key
        self.combo.blockSignals(True)
        self.combo.clear()
        for d in destination.all_modes(cfg.get("custom")):
            self.combo.addItem(_("{mode}  (custom)", mode=d.name) if d.custom else d.name, d.key)
        self.combo.setCurrentIndex(max(0, self.combo.findData(current)))
        self.combo.blockSignals(False)
        c = self.mw.cfg
        for w in (self.chk_mono, self.chk_level, self.cb_duck, self.chk_gate,
                  self.chk_auto):
            w.blockSignals(True)
        self.chk_auto.setChecked(bool(cfg.get("auto")))
        self.chk_gate.setChecked(bool(c.mic_gate))
        self.chk_mono.setChecked(bool(c.send_mono))
        self.chk_level.setChecked(bool(c.voice_level))
        i = min(range(len(DUCK_LABELS)), key=lambda k: abs(DUCK_LABELS[k][1] - c.duck_db))
        self.cb_duck.setCurrentIndex(i)
        for w in (self.chk_mono, self.chk_level, self.cb_duck, self.chk_gate,
                  self.chk_auto):
            w.blockSignals(False)
        self._show()

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()   # the other copy (Setup tab / Settings) may have changed it

    def _show(self):
        cfg = self._cfg()
        p = profiles.current(cfg)
        self.now.setText(html.escape(profiles.explain(cfg, getattr(self.mw, "mode_why", ""))))
        self.advanced.setVisible(p is profiles.ADVANCED)
        self.desc.setText(describe(destination.resolve(cfg)))
        self._show_suggestion()
        btn = getattr(self.mw, "mode_btn", None)   # the tab rail's
        if btn is not None:
            btn.refresh()

    def show_help(self):
        dlg = ModesHelp(self.mw, self)
        dlg.place(self.help_btn)
        dlg.exec()

    def _simple_clicked(self, b):
        key = next(k for k, w in self.buttons.items() if w is b)
        if key == profiles.current(self._cfg()).key:
            return
        set_simple(self.mw, key)
        self.refresh()

    def _better(self):
        """(simple mode key, hint) when something seen suits another simple mode."""
        p = profiles.current(self._cfg())
        h = profiles.better(p, getattr(self.mw, "voice_hints", ()))
        return (h.simple, h) if h else (None, None)

    def _suggested(self) -> str | None:
        """Advanced: the mode the game in front calls for, if it isn't the one picked."""
        if profiles.current(self._cfg()) is not profiles.ADVANCED:
            return None
        key = getattr(self.mw, "voice_suggestion", None)
        if key not in destination.BUILTIN_BY_KEY:
            return None
        return None if destination.resolve(self._cfg()).key == key else key

    def _on_voice_engine(self, _key):
        self.refresh()   # a simple mode or *Pick the mode by itself* may have switched

    def _auto_changed(self, on: bool):
        self._cfg()["auto"] = bool(on)
        self._cfg()["simple"] = profiles.ADVANCED.key   # it's Advanced's switch
        self.mw._save_later()
        if on:
            self.mw.appsetctl._auto_dest()
            self.refresh()

    def _show_suggestion(self):
        key = self._suggested()
        simple, hint = self._better()
        if key:
            why = html.escape(getattr(self.mw, "voice_why", "") or (
                _("The game you have open uses {voice} for voice chat",
                  voice=voicesdk.NAMES.get(key, key))))
            self.suggest_text.setText(
                _("{why}: <b>{label}</b> suits it.",
                  why=why, label=destination.BUILTIN_BY_KEY[key].name))
        elif simple and hint is not None:   # (given together)
            self.suggest_text.setText(
                _("{why}: <b>{label}</b> mode suits it.",
                  why=html.escape(hint.why), label=profiles.BY_KEY[simple].name))
        self.suggest.setVisible(bool(key or simple))

    def _use_suggestion(self):
        key = self._suggested()
        if key:
            self.combo.setCurrentIndex(max(0, self.combo.findData(key)))
            return
        simple, _hint = self._better()
        if simple:
            set_simple(self.mw, simple)
            self.refresh()

    def _picked(self, i: int):
        key = self.combo.itemData(i)
        if key is None:
            return
        d = self._cfg()
        d["mode"] = key
        d["simple"] = profiles.ADVANCED.key   # picked by name: stays exactly that
        destination.apply(self.mw.cfg, self.mw.engine)
        self.mw._save_later()
        self._show()

    def _send_changed(self, *__):
        c = self.mw.cfg
        c.send_mono = self.chk_mono.isChecked()
        c.duck_db = float(self.cb_duck.currentData())
        c.mic_gate = self.chk_gate.isChecked()
        c.voice_level = self.chk_level.isChecked()
        apply_send(c, self.mw.engine)
        self.mw._save_later()

    def edit_custom(self):
        dlg = CustomDestDialog(self.mw, self)
        dlg.exec()
        self.refresh()


class CustomDestDialog(QDialog):
    """Add / edit / remove custom destination modes. Edits land in the config (and
    on the engine, if the edited mode is the one in use) as they're made."""
    KEEP_OPEN = True   # a click outside doesn't close it: it would lose work
    changed = Signal()

    def __init__(self, mw, parent=None):
        super().__init__(parent or mw)
        fit.watch(self)
        self.mw = mw
        self.setWindowTitle(_("Custom destination modes"))
        self.setMinimumSize(640, 420)
        cfg = mw.cfg.dest if isinstance(mw.cfg.dest, dict) else {}
        mw.cfg.dest = cfg
        raw = cfg.get("custom")
        self.items: list[dict] = ([d for d in raw if isinstance(d, dict)]
                                  if isinstance(raw, list) else [])
        cfg["custom"] = self.items
        self._loading = False

        self.setMinimumWidth(680)
        f = framed(self, _("Custom destination modes"), _(
            "Your own sound modes, for a voice chat the built-in ones don't cover."))
        self.setMaximumWidth(16777215)   # two panes: as wide as its words need
        self.about = about = info_button(_("What are custom modes?"))
        about.clicked.connect(self.show_about)   # (a card, as every ⓘ on the Setup tab)
        f.header.insertWidget(f.header.indexOf(f.close_btn), about, 0,
                              Qt.AlignmentFlag.AlignTop)   # the ⓘ, before the ✕
        body = QHBoxLayout()
        body.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(8)
        self.list = EmptyList(_("No custom modes yet. Fill in the form to make one."), "sliders")
        self.list.setObjectName("pointlist")   # the theme's rows (a plain list: Windows blue)
        self.list.setMinimumWidth(200)
        self.list.currentRowChanged.connect(self._select)
        left.addWidget(self.list, 1)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.b_add = QPushButton(_("Add"))
        icons.set_icon(self.b_add, "plus")
        self.b_add.clicked.connect(self.add)
        self.b_copy = QPushButton(_("Copy built-in"))
        icons.set_icon(self.b_copy, "copy")
        self.b_copy.setToolTip(_("Start from one of the measured modes"))
        self.b_copy.clicked.connect(self.copy_builtin)
        self.b_del = icon_button("trash", _("Remove"))
        self.b_del.clicked.connect(self.remove)
        for b in (self.b_add, self.b_copy, self.b_del):
            btns.addWidget(b)
        btns.addStretch(1)
        left.addLayout(btns)
        self.undo_bar = UndoBar(_("Put the mode back, as it was"))
        left.addWidget(self.undo_bar)
        body.addLayout(left, 1)

        self.form_box = QFrame()
        self.form_box.setObjectName("card")
        form = QFormLayout(self.form_box)
        form.setContentsMargins(14, 12, 14, 14)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.name = QLineEdit()
        self.name.setMaxLength(40)
        self.name.textEdited.connect(self._edited)
        form.addRow(_("Name"), self.name)
        self.ceiling = QComboBox()
        for hz in CEILINGS:
            self.ceiling.addItem(ceiling_label(hz), hz)
        self.ceiling.currentIndexChanged.connect(self._edited)
        form.addRow(_("Frequencies"), self.ceiling)
        self.bass, bass_row = self._slider(_("sub-bass turned into harmonics the codec keeps"))
        form.addRow(_("Sub-bass"), bass_row)
        self.lowcut = QComboBox()
        for hz in LOWCUTS:
            self.lowcut.addItem(lowcut_label(hz), hz)
        self.lowcut.setToolTip(_("The chat throws the deepest bass away anyway. Cutting it here "
                                 "stops it pulling the whole sound down in the limiter, and each "
                                 "sound is turned back up by what the cut took from it"))
        self.lowcut.currentIndexChanged.connect(self._edited)
        form.addRow(_("Bass cut"), self.lowcut)   # ("Deep bass" read as Sub-bass, above)
        self.comp, comp_row = self._slider(
            _("evens the level out for the service's gate / auto gain"))
        form.addRow(_("Compressor"), comp_row)
        self.mono = WrapCheck(_("Mono (the service captures a mono mic)"))   # (wraps, never cut)
        self.mono.toggled.connect(self._edited)
        form.addRow("", self.mono)
        self.note = QLineEdit()
        self.note.setMaxLength(destination.NOTE_MAX)
        self.note.setPlaceholderText(_("e.g. Mumble at 72 kbps, TeamSpeak"))
        self.note.textEdited.connect(self._edited)
        form.addRow(_("Notes"), self.note)
        no_wheel(self.ceiling, self.lowcut, self.bass, self.comp)
        body.addWidget(self.form_box, 2)
        f.body.addLayout(body, 1)
        f.close_btn.clicked.disconnect()
        f.close_btn.clicked.connect(self.accept)   # (edits are saved as they're made)
        self.b_close = f.add_button(_("Close"), primary=True)
        self.b_close.clicked.connect(self.accept)
        self._fill()
        self._body = body
        self._stack_if_narrow(mw)

    def _stack_if_narrow(self, mw):
        """In a window narrower than the two panes side by side (a 480 px window), the list
        goes above the form, so the card fits inside the window (it hung far out over the
        desktop); a short list, as it holds a few modes. It scrolls if the window is short."""
        from soundboard.ui.kit.dialogs.modalframe import SHADOW
        if mw.window().width() >= self.minimumWidth():   # (the card's width: 680)
            return
        self._body.setDirection(QBoxLayout.Direction.TopToBottom)
        self.list.setMinimumWidth(0)
        self.list.setFixedHeight(120)
        self.setMinimumSize(0, 0)
        self.setMinimumWidth(max(360, mw.window().width() - 2 * SHADOW))

    def toast_area(self) -> QRect:
        """Where the "Removed … · Undo" card goes (kit/toast.py): in the Close row, left of
        Close, so it covers none of the form while it shows."""
        b = self.b_close
        if not b.isVisible():
            return QRect()
        at = b.mapTo(self, QPoint(0, 0))
        frame = self.findChild(QFrame, "modalframe")
        left = frame.mapTo(self, QPoint(0, 0)).x() + 12 if frame is not None else 0
        # centred on the button: a one-line card (62 px with its shadow's room) is taller,
        # so it reaches a little into the gap over the row and the panel's foot
        mid = at.y() + b.height() // 2
        return QRect(QPoint(left, mid - 60), QPoint(at.x() - 1, mid + 30))

    def show_about(self):
        """The ⓘ: what a custom mode is, as a card under it (its right edge on the ⓘ's,
        kept inside the window and on the screen), like the Setup tab's other ⓘ cards."""
        from PySide6.QtCore import QPoint
        card = InfoCard(_("Custom modes"), text=_(
            "A mode tells Onion Board what a voice chat does to your sounds: which pitches it "
            "cuts, how much deep bass it loses, how hard it evens out the volume and whether "
            "it's mono. Onion Board then shapes your sounds so they come through clearly."
            "<br><br>The built-in modes were measured on real voice chats. For one they don't "
            "cover, press <b>Copy built-in</b>, start from the closest one and change what's "
            "different."), rich=True, parent=self.mw)   # (the window's, as the solid ones)
        card.fit_height()   # wrapped text: as tall as the words need at its width
        b = self.about
        at = (b.mapToGlobal(QPoint(b.width(), b.height() + 4)) - card.panel_offset
              - QPoint(card.frame.width(), 0))
        card.place_at(at.x(), at.y())   # inside the window and on the screen
        card.exec()
        card.deleteLater()

    # ------------------------------------------------------------------ widgets
    def _slider(self, tip: str) -> tuple[QSlider, QWidget]:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        s = QSlider(Qt.Orientation.Horizontal)
        s.setRange(0, 100)
        s.setToolTip(tip)
        lbl = QLabel("0%")
        lbl.setFixedWidth(40)
        lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        s.valueChanged.connect(lambda v: lbl.setText(f"{v}%"))
        s.valueChanged.connect(self._edited)
        h.addWidget(s, 1)
        h.addWidget(lbl)
        return s, w

    # ------------------------------------------------------------------ list
    def _add_row(self, label: str):
        """A mode's row, as tall as Recently deleted's (room round the words)."""
        li = QListWidgetItem(label)
        li.setSizeHint(QSize(0, LIST_ROW_H))
        self.list.addItem(li)

    def _fill(self, select: int | None = None):
        self.list.blockSignals(True)
        self.list.clear()
        for raw in self.items:
            self._add_row(Dest.from_dict(raw).label)
        self.list.blockSignals(False)
        if self.items:
            self.list.setCurrentRow(min(select if select is not None else 0, len(self.items) - 1))
        self._select(self.list.currentRow())

    def _select(self, row: int):
        # The form is always usable: with no mode picked, the first edit makes one
        # (a disabled form looked the same and just ignored clicks and typing).
        ok = 0 <= row < len(self.items)
        self.b_del.setEnabled(ok)
        d = Dest.from_dict(self.items[row]) if ok else Dest("", "", 0, 0.5, 0.4, True)
        self._loading = True
        self.name.setText(d.label)
        self.ceiling.setCurrentIndex(max(0, self.ceiling.findData(d.ceiling)))
        if self.ceiling.findData(d.ceiling) < 0:      # a hand-edited value: keep it
            self.ceiling.insertItem(1, ceiling_label(d.ceiling), d.ceiling)
            self.ceiling.setCurrentIndex(1)
        self.bass.setValue(round(d.bass * 100))
        self.lowcut.setCurrentIndex(max(0, self.lowcut.findData(d.lowcut)))
        self.comp.setValue(round(d.comp * 100))
        self.mono.setChecked(d.mono)
        self.note.setText(d.note)
        self.note.setCursorPosition(0)   # its start (a long one showed its end, mid-word)
        self._loading = False

    def _new_key(self) -> str:
        used = {d.get("key") for d in self.items} | set(destination.BUILTIN_BY_KEY)
        n = 1
        while f"custom{n}" in used:
            n += 1
        return f"custom{n}"

    def add(self):
        self.items.append(Dest(self._new_key(), _("My mode {n}", n=len(self.items) + 1), 0,
                               0.5, 0.4, True).to_dict())
        self._fill(len(self.items) - 1)
        self._commit()
        self.name.setFocus()
        self.name.selectAll()

    def copy_builtin(self):
        modes = [d for d in destination.BUILTIN if d.active]
        names = [d.label for d in modes]
        pick = modalframe.ask_choice(self, _("Copy a built-in mode"), _("Start from"), names,
                                     verb=_("Copy"))
        if pick not in names:
            return
        src = modes[names.index(pick)]   # by place: the shown label may be translated
        raw = src.to_dict()
        # its name and notes as the list shows them, both in your language (the notes
        # stayed English when only the name was translated)
        raw.update(key=self._new_key(), label=_("{label} (copy)", label=src.name),
                   note=src.about[:destination.NOTE_MAX])
        self.items.append(raw)
        self._fill(len(self.items) - 1)
        self._commit()

    def remove(self):
        row = self.list.currentRow()
        if not (0 <= row < len(self.items)):
            return
        gone = self.items.pop(row)
        cfg = self.mw.cfg.dest
        was_on = cfg.get("mode") == gone.get("key")
        if was_on:
            cfg["mode"] = "off"
        self._fill(row)
        self._commit()
        name = gone.get("label") or _("mode")
        self.undo_bar.show_for(
            _("Removed “{name}”: Who's listening is Off now", name=name) if was_on
            else _("Removed “{name}”", name=name),
            lambda: self._put_back(row, gone, was_on))

    def _put_back(self, row: int, raw: dict, was_on: bool):
        if raw.get("key") in {d.get("key") for d in self.items}:
            return
        row = min(row, len(self.items))
        self.items.insert(row, raw)
        if was_on and self.mw.cfg.dest.get("mode") == "off":
            self.mw.cfg.dest["mode"] = raw.get("key")
        self._fill(row)
        self._commit()

    # ------------------------------------------------------------------ edits
    def _edited(self, *__):
        if self._loading:
            return
        row = self.list.currentRow()
        if not (0 <= row < len(self.items)):       # nothing picked: this edit makes a mode
            self.items.append(Dest(self._new_key(), "", 0, 0.5, 0.4, True).to_dict())
            row = len(self.items) - 1
            self.list.blockSignals(True)
            self._add_row("")
            self.list.setCurrentRow(row)
            self.list.blockSignals(False)
            self.b_del.setEnabled(True)
        raw = self.items[row]
        raw.update(label=self.name.text().strip() or _("My mode {n}", n=row + 1),
                   ceiling=int(self.ceiling.currentData() or 0),
                   bass=self.bass.value() / 100, comp=self.comp.value() / 100,
                   lowcut=int(self.lowcut.currentData() or 0),
                   mono=self.mono.isChecked(), note=self.note.text().strip())
        item = self.list.item(row)
        if item is not None and item.text() != raw["label"]:
            item.setText(raw["label"])
        self._commit()

    def _commit(self):
        destination.apply(self.mw.cfg, self.mw.engine)   # picks up edits to the mode in use
        self.mw._save_later()
        self.changed.emit()
