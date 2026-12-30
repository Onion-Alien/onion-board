"""Edit sound's Advanced view (features/sounds/editor/dialogs.py `EditDialog`): a bigger window with
the pad's picture, name and hotkey on top, its waveform pinned under them (trim handles,
ruler, zoom, splices, the fades drawn on it), and under that one section at a time:
Speed & loudness, Fades, Effects, Equalizer or Splices, picked from tabs
(a labelled picker over the panel when the window is too narrow for the tabs). It shows
the same widgets as the Simple view, moved here, so both views are always the same
draft; switching sections or views keeps the selection, zoom, playhead and Undo.

`ModeSwitch` is the Simple | Advanced switch, `EffectPicker` the Add effect pop-up."""
from __future__ import annotations

import html
import threading
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QFrame,
                               QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QTabBar, QPushButton,
                               QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from engine.dsp import voicefx
from engine.dsp import soundfx
from soundboard.i18n import _
from soundboard.sounds.library import original_peaks
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.layout.layouts import take_out
from soundboard.ui.kit.dialogs.modalframe import SHADOW, ModalFrame
from soundboard.ui.kit.panels.panel import card, hint_label, icon_button, section_label
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.ui.kit.layout.steadyscroll import sided
from soundboard.features.sounds.editor.splicepanel import SpliceBar, SpliceList
from soundboard.features.effects.effectrow import ADDON_GROUP, FX_ICONS, GROUPS

if TYPE_CHECKING:
    from soundboard.features.sounds.editor.dialogs import EditDialog

WIDE_PX = 900       # from this wide, the tabs; narrower, a picker over the panel
TWO_COLS_PX = 680   # px: from this wide, the panel's sliders sit in two columns
ADV_THUMB = 40      # px: the pad's picture on the top line
BODY_MIN_H = 200    # px: the sections' least height (the waveform gives way first)
SECTIONS = ("speed", "fades", "effects", "eq", "splices")
SECTION_ICONS = {"speed": "volume", "fades": "wave", "effects": "sliders", "eq": "columns",
                 "splices": "scissors"}
OLD_PAGES = ("speed", "effects", "eq")   # show_page's numbers: the three pages it had
FINE_PEAKS = 2400   # the big waveform's peaks: enough to zoom in sixteen times
PICKER_COLS = 3
BUTTON_GROW = 2      # px: the editor's button row, a touch bigger than plain buttons
EQ_TOP = 5           # px: see attach()
QWIDGETSIZE_MAX = (1 << 24) - 1   # Qt's "no maximum"


def key_names(key: QKeySequence.StandardKey) -> str:
    """The keys that do `key` here, as this system writes them ("Ctrl+Z")."""
    seqs = QKeySequence.keyBindings(key)
    return " / ".join(s.toString(QKeySequence.SequenceFormat.NativeText)
                      for s in seqs[:2] if not s.isEmpty())


class ModeSwitch(QWidget):
    """Simple | Advanced, as two exclusive buttons. `picked(advanced)` on a click."""
    picked = Signal(bool)

    def __init__(self, advanced: bool = False, slim: bool = False):
        """`slim`: as tall as a tab row (it squeezed the words)."""
        super().__init__()
        self.setObjectName("modeswitch")   # (themesheet: one track, the picked side lit)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        h = QHBoxLayout(self)
        h.setContentsMargins(*((2, 1, 2, 1) if slim else (3, 3, 3, 3)))
        h.setSpacing(2)
        self._group = QButtonGroup(self)
        self.simple = QPushButton(_("Simple"))
        self.advanced = QPushButton(_("Advanced"))
        self.simple.setToolTip(_("The settings most people change, on one page"))
        self.advanced.setToolTip(_("A bigger window: the waveform stays on top, with one "
                                   "group of settings at a time under it"))
        for b in (self.simple, self.advanced):
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self._group.addButton(b)
            h.addWidget(b)
        self.set_advanced(advanced)
        self.simple.clicked.connect(lambda: self.picked.emit(False))
        self.advanced.clicked.connect(lambda: self.picked.emit(True))
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def set_advanced(self, on: bool):
        (self.advanced if on else self.simple).setChecked(True)


class EffectPicker(QWidget):
    """Add effect: every effect in its group as a tile (its icon, name, and what it does
    as the tooltip), a search box over them, on the shared card frame (a soft shadow,
    its edge, a ✕). The ones on are ticked; a click turns one on (or off again). Closes
    on a click outside, Esc or the ✕."""

    def __init__(self, effects, parent: QWidget, added=None):
        """`added(etype)`: one was turned on (the list brings it into view)."""
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.effects = effects
        self.added = added
        outer = QVBoxLayout(self)
        outer.setContentsMargins(SHADOW, SHADOW // 2, SHADOW, SHADOW + 4)   # shadow falls down
        self.frame = ModalFrame(_("Add effect"), mascot="")
        self.frame.setMinimumWidth(460)
        self.frame.close_btn.clicked.connect(self.close)
        self.shadow = QGraphicsDropShadowEffect(self.frame)
        self.shadow.setBlurRadius(32)
        self.shadow.setOffset(0, 6)
        self.frame.setGraphicsEffect(self.shadow)
        outer.addWidget(self.frame)
        v = self.frame.body
        v.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText(_("Search effects"))
        self.search.setAccessibleName(_("Search effects"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        v.addWidget(self.search)
        self.tiles: dict[str, QPushButton] = {}
        self._parts: list[tuple[QLabel, QWidget, list[str]]] = []
        grouped = {t for _t, types in GROUPS for t in types}
        for title, types in (*GROUPS,
                             (ADDON_GROUP, [t for t in effects.rows if t not in grouped])):
            types = [t for t in types if t in effects.rows]
            if not types:
                continue
            head = section_label(title)
            box = QWidget()
            box.setObjectName("modalpoint")   # (see-through on the frame)
            g = QGridLayout(box)
            g.setContentsMargins(0, 0, 0, 0)
            g.setSpacing(8)
            for i, t in enumerate(types):
                cls = effects.rows[t].cls
                b = QPushButton(voicefx.shown(cls.name))
                b.setToolTip(voicefx.shown(cls.description))
                b.setCheckable(True)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.clicked.connect(lambda on, t=t: self._pick(t, on))
                g.addWidget(b, i // PICKER_COLS, i % PICKER_COLS)
                self.tiles[t] = b
            for c in range(PICKER_COLS):
                g.setColumnStretch(c, 1)
            v.addWidget(head)
            v.addWidget(box)
            self._parts.append((head, box, types))
        self.nothing = hint_label(_("No effect has that name."))
        self.nothing.hide()
        v.addWidget(self.nothing)
        self.sync()

    def sync(self):
        """Tick the ones that are on."""
        for t, b in self.tiles.items():
            on = self.effects.rows[t].chk.isChecked()
            b.setChecked(on)
            icons.set_icon(b, "check" if on else FX_ICONS.get(t, "sliders"),
                           "accent_hi" if not on else None, size=14)

    def _pick(self, etype: str, on: bool):
        self.effects.turn_on(etype, on)
        self.sync()
        if on:
            self.close()
            if self.added is not None:
                self.added(etype)

    def _filter(self, text: str):
        words = text.casefold().split()
        any_shown = False
        for head, box, types in self._parts:
            shown = 0
            for t in types:
                b = self.tiles[t]
                hay = f"{b.text()} {b.toolTip()}".casefold()
                ok = all(w in hay for w in words)
                b.setVisible(ok)
                shown += ok
            head.setVisible(bool(shown))
            box.setVisible(bool(shown))
            any_shown = any_shown or bool(shown)
        self.nothing.setVisible(not any_shown)
        self._fit()

    def _fit(self):
        """As tall as what's shown now, its top where it was (a search hides tiles:
        without this the frame kept its height and the header slid down its middle)."""
        # the tile grids, then the frame, then this redo their layouts one posted event
        # after another: done now, so the size below is for what's shown now
        for _pass in range(4):
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        self.resize(self.width(), self.sizeHint().height())

    def show_under(self, anchor: QWidget):
        self.shadow.setColor(QColor(0, 0, 0, 60 if theme.is_light() else 150))   # (the theme now)
        self.sync()
        self.search.clear()
        self.adjustSize()
        self._fit()
        at = anchor.mapToGlobal(QPoint(0, anchor.height() + 6))
        screen = fit.screen_room(anchor)
        x = min(at.x(), screen.right() - self.width() - 8)
        y = at.y()
        if y + self.height() > screen.bottom() - 8:   # no room under it: above it
            y = anchor.mapToGlobal(QPoint(0, 0)).y() - self.height() - 6
        self.move(max(x, screen.left() + 8), max(y, screen.top() + 8))
        self.show()
        self.search.setFocus(Qt.FocusReason.PopupFocusReason)


class AdvancedView(QWidget):
    """The Advanced layout around EditDialog `d`'s own widgets (see the module doc)."""
    fine_read = Signal(int, object)   # (which sound, peaks) from the waveform worker
    section_changed = Signal(str)     # a section picked (its key, SECTIONS)

    def __init__(self, d: EditDialog):
        super().__init__()
        self.d = d
        eff = d.effects
        self._gen = 0
        self._pinned = None   # the window's size when the waveform's height was pinned
        self._section = "effects"
        self._scrolls: list[QScrollArea] = []
        self.fine_read.connect(self._on_fine)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)

        # the top line: (Bun,) the pad's picture, its name and hotkey (the same as
        # Simple's), then the Simple | Advanced switch
        top = self.top = QHBoxLayout()
        top.setSpacing(10)
        self.thumb = QLabel()
        self.thumb.setFixedSize(ADV_THUMB, ADV_THUMB)
        self.thumb.setAccessibleName(_("Picture"))
        top.addWidget(self.thumb, 0, Qt.AlignmentFlag.AlignVCenter)
        self.name = QLineEdit(d.name.text())
        self.name.setFont(d.name.font())
        self.name.setAccessibleName(_("Name"))
        self.name.setMinimumWidth(180)
        self.name.setMaximumWidth(420)
        self.name.textChanged.connect(lambda t: d.name.text() != t and d.name.setText(t))
        d.name.textChanged.connect(lambda t: self.name.text() != t and (
            self.name.setText(t), self.name.hasFocus() or self.name.setCursorPosition(0)))
        self.name.setCursorPosition(0)   # (a long one shows its start)
        top.addWidget(self.name, 1)
        self.hk = QPushButton(d.hk_btn.text())
        self.hk.setAccessibleName(_("Hotkey"))
        icons.set_icon(self.hk, "keyboard")
        self.hk.clicked.connect(d._capture)
        top.addWidget(self.hk)
        top.addStretch(1)
        self.switch = ModeSwitch(True)
        top.addWidget(self.switch)
        v.addLayout(top)

        # the waveform, pinned: Undo / Redo, fade buttons, zoom; then the trim (big)
        self.editor, ev = card()
        self.editor.setProperty("soundEditor", True)
        bar = self.bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_undo = QPushButton(_("Undo"))
        icons.set_icon(self.btn_undo, "undo_line")
        self.btn_undo.setToolTip(_("Undo ({keys})",
                                   keys=key_names(QKeySequence.StandardKey.Undo)))
        self.btn_undo.clicked.connect(d.undo)
        self.btn_redo = QPushButton(_("Redo"))
        icons.set_icon(self.btn_redo, "redo_line")
        self.btn_redo.setToolTip(_("Redo ({keys})",
                                   keys=key_names(QKeySequence.StandardKey.Redo)))
        self.btn_redo.clicked.connect(d.redo)
        bar.addWidget(self.btn_undo)
        bar.addWidget(self.btn_redo)
        self.show_undo(False, False)   # (the window lights them once there's a step)
        bar.addStretch(1)
        self.splices = SpliceBar(d)
        d.btn_preview.clicked.connect(lambda: self.splices.trim.clear_solo())
        bar.addWidget(self.splices)
        bar.addSpacing(8)
        self.btn_out, self.btn_in = QPushButton(), QPushButton()
        self.btn_fit = QPushButton()
        icons.set_icon(self.btn_out, "minus")   # (drawn: a typed + and - sat off centre)
        icons.set_icon(self.btn_in, "plus")
        icons.set_icon(self.btn_fit, "expand")
        for b, tip in ((self.btn_out, _("Zoom out")), (self.btn_in, _("Zoom in")),
                       (self.btn_fit, _("Show the whole sound"))):
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            bar.addWidget(b)
        self.btn_out.clicked.connect(lambda: self._zoom(0.5))
        self.btn_in.clicked.connect(lambda: self._zoom(2.0))
        self.btn_fit.clicked.connect(lambda: self._zoom(None))
        ev.addLayout(bar)
        self._bar_words = [(b, b.text()) for b in (self.btn_undo, self.btn_redo)]
        self.splices.installEventFilter(self)
        self.editor.installEventFilter(self)
        for b in (self.btn_undo, self.btn_redo, *self.splices.fades.values(), self.btn_out,
                  self.btn_in, self.btn_fit):
            b.setProperty("roomier", True)   # a touch bigger (the theme: 1 px more padding)
            b.style().unpolish(b)   # (already styled once: its size was asked for)
            b.style().polish(b)
        for b in (self.btn_out, self.btn_in, self.btn_fit):
            b.setFixedWidth(36 + BUTTON_GROW)
        self.trim_box = QVBoxLayout()
        self.trim_box.setContentsMargins(0, 0, 0, 0)
        ev.addLayout(self.trim_box, 1)
        v.addWidget(self.editor, 2)

        # a splice clicked: the sections under it are that splice's own now (EffectsPanel)
        self.part_bar = QFrame()
        self.part_bar.setObjectName("partbar")
        pb = QHBoxLayout(self.part_bar)
        pb.setContentsMargins(12, 6, 6, 6)
        pb.setSpacing(10)
        self.part_icon = QLabel()
        pb.addWidget(self.part_icon)
        self.part_text = QLabel()
        self.part_text.setWordWrap(True)
        self.part_text.setToolTip(_("They're heard whenever the sound plays through this "
                                    "splice, and in its own Play now, Save as new pad and "
                                    "Copy (right-click it)"))
        pb.addWidget(self.part_text, 1)
        self.part_name = icon_button("rename", _("Name this splice"), size=16)
        self.part_name.clicked.connect(
            lambda: self.d.effects.part is not None
            and self.splices.rename(self.d.effects.part))
        pb.addWidget(self.part_name)
        self.part_whole = QPushButton(_("Back to the whole sound"))
        self.part_whole.setToolTip(_("The settings below change the whole sound again (Esc "
                                     "on the waveform does it too)"))
        self.part_whole.clicked.connect(lambda: self.d.effects.trim.wave.pick(None))
        pb.addWidget(self.part_whole)
        self.part_bar.hide()
        v.addWidget(self.part_bar)
        eff.part_picked.connect(self._show_part)
        self._hook_part_times()

        # Fades: the Simple page's own sliders, mirrored, and drawn on the waveform
        self.fades = QWidget()
        fl = QVBoxLayout(self.fades)
        fl.setContentsMargins(sided(self.fades, 0, 4, 8, 0))
        fl.setSpacing(12)
        fg = QGridLayout()
        fg.setHorizontalSpacing(24)
        fl.addLayout(fg)
        self.fade_in = d._fade_cell(fg, 0, 0, _("Fade in"), d.fade_in.value() / 10,
                                    d.fade_in.toolTip())
        self.fade_out = d._fade_cell(fg, 0, 1, _("Fade out"), d.fade_out.value() / 10,
                                     d.fade_out.toolTip())
        for mine, theirs in ((self.fade_in, d.fade_in), (self.fade_out, d.fade_out)):
            mine.valueChanged.connect(theirs.setValue)
            theirs.valueChanged.connect(mine.setValue)
        fl.addWidget(hint_label(_("The fades are the ends of the volume line on the "
                                  "waveform: drag its points there for more.")))
        fl.addStretch(1)

        # Splices: each one's times and buttons, Combine splices
        self.splice_list = SpliceList(self.splices)

        # A single row for tabs and actions. A picker takes over at small widths.
        self.body, bv = card()
        self.body.setProperty("soundEditor", True)
        self._body_lay = bv
        bv.setContentsMargins(14, 8, 12, 12)
        titles = {"speed": _("Speed & loudness"), "fades": _("Fades"),
                  "effects": _("Effects"), "eq": _("Equalizer"), "splices": _("Splices")}
        self.nav = QTabBar()
        self.nav.setObjectName("editsections")
        self.nav.setAccessibleName(_("Sections"))
        self.nav.setExpanding(False)
        self.nav.setDrawBase(False)
        self.nav.setIconSize(QSize(16, 16))
        for key in SECTIONS:
            self.nav.addTab(icons.icon(SECTION_ICONS[key], checked_color="text_hi"),
                            titles[key].replace("&", "&&"))
        self.nav.currentChanged.connect(lambda r: self.show_section(SECTIONS[r]))
        self.section_panel = QWidget()
        right = self._panel_lay = QVBoxLayout(self.section_panel)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(8)
        bv.addWidget(self.section_panel, 1)
        self.pick_row = QWidget()
        pr = QHBoxLayout(self.pick_row)
        pr.setContentsMargins(0, 0, 0, 0)
        pr.setSpacing(8)
        pick_lbl = QLabel(_("Section"))
        pick_lbl.setObjectName("muted")
        pr.addWidget(pick_lbl)
        self.picker_box = QComboBox()
        self.picker_box.setAccessibleName(_("Section"))
        for key in SECTIONS:
            self.picker_box.addItem(icons.icon(SECTION_ICONS[key]), titles[key], key)
        no_wheel(self.picker_box)
        self.picker_box.activated.connect(lambda i: self.show_section(SECTIONS[i]))
        pick_lbl.setBuddy(self.picker_box)
        pr.addWidget(self.picker_box)
        self.pick_row.hide()
        self.splices.count_changed.connect(self._show_count)
        self._show_count(len(eff.trim.wave.splices))
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(self.nav)
        head.addWidget(self.pick_row)
        head.addStretch(1)
        self.fx_head_box = QWidget()
        # Keep the taller action row in the layout so switching sections
        # leaves both the navigation and the page below in place.
        policy = self.fx_head_box.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.fx_head_box.setSizePolicy(policy)
        self.fx_head = QHBoxLayout(self.fx_head_box)
        self.fx_head.setContentsMargins(0, 0, 0, 0)
        self.fx_head.setSpacing(8)
        self.fx_head.addWidget(eff.add_effect)
        head.addWidget(self.fx_head_box)
        right.addLayout(head)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        self.holders: dict[str, QVBoxLayout] = {}
        for key in SECTIONS:
            page = QWidget()
            hl = QVBoxLayout(page)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(8)
            self.stack.addWidget(page)
            self.holders[key] = hl
        for key, w in (("fades", self.fades), ("splices", self.splice_list)):
            s = QScrollArea()
            s.setWidgetResizable(True)
            s.setFrameShape(QScrollArea.Shape.NoFrame)
            s.setWidget(w)
            self.holders[key].addWidget(s, 1)
        self.body.setMinimumHeight(BODY_MIN_H)
        v.addWidget(self.body, 3)
        self.section_panel.installEventFilter(self)   # its width: one column or two
        self._refit = QTimer(self)
        self._refit.setSingleShot(True)
        self._refit.setInterval(0)
        self._refit.timeout.connect(self._fit_body)
        self.wide = True

        eff.add_effect.clicked.connect(self._pick_effect)
        self.picker: EffectPicker | None = None
        self.show_thumb()

    # ------------------------------------------------------------------ in and out

    def show_undo(self, undo: bool, redo: bool):
        """Undo / Redo lit when there's a step to take. The one just clicked keeps the
        keyboard focus: greyed by busy.set_busy, not setEnabled(False) (that moves the
        focus on to the next control)."""
        for b, on in ((self.btn_undo, undo), (self.btn_redo, redo)):
            if not on and b.hasFocus():
                busy.set_busy(b, True)
                continue
            busy.set_busy(b, False)
            b.setEnabled(on)

    def set_locked(self, on: bool):
        """Edit sound's Lock: everything here that changes the sound is greyed (its pages
        still scroll, the waveform zooms and plays, splices play)."""
        for w in (self.name, self.hk, self.fades, self.fx_head_box, self.part_name):
            w.setEnabled(not on)
        self.splices.set_locked(on)
        self.splice_list.fill()
        if on and self.picker is not None:
            self.picker.close()

    def attach(self, scrolls: list[QScrollArea], width: int):
        """Show the dialog's three pages (their scroll areas) in their sections, the trim
        big on top, the tabs or (`width` too narrow) the picker."""
        d, eff = self.d, self.d.effects
        self._scrolls = scrolls
        for key, s in zip(("speed", "effects", "eq"), scrolls):
            if self.holders[key].indexOf(s) < 0:
                self.holders[key].addWidget(s, 1)
            s.show()
        # the trim: out of Simple's Trim card, into the editor
        self._move_trim(self.trim_box)
        eff.trim_hint.hide()
        eff.trim_kept.hide()
        for lab in eff.eq.findChildren(QLabel):   # its section says Equalizer already
            if lab.objectName() == "section":
                lab.hide()
        eff.eq.layout().setContentsMargins(0, EQ_TOP, 0, 0)
        eff.eq.set_slim(True)
        eff.set_compact(True)
        self.d._show_line()
        self.hk.setText(d.hk_btn.text())
        self.show_thumb()
        self.splice_list.hook()
        self.set_wide(self.fits(width), force=True)
        self.show_section(self._section)
        eff.set_two_cols(self.section_panel.width() >= TWO_COLS_PX)
        self._fit_body()

    def detach(self):
        """Give the pages and the trim back to the Simple view."""
        eff = self.d.effects
        for s in self._scrolls:
            for hl in self.holders.values():
                if (j := hl.indexOf(s)) >= 0:
                    take_out(hl, j)
            s.hide()
            s.setParent(self.d)   # (hidden, but freed with the window: EditDialog)
        self._move_trim(eff.trim_box.layout(), 0)
        eff.trim_kept.setVisible(eff.trim.length > 0)
        eff.trim_hint.setVisible(eff.trim.length <= 0)
        for lab in eff.eq.findChildren(QLabel):
            if lab.objectName() == "section":
                lab.show()
        eff.eq.layout().setContentsMargins(0, 0, 0, 0)
        eff.eq.set_slim(False)
        eff.set_compact(False)
        if self.picker is not None:
            self.picker.close()

    def show_thumb(self):
        self.thumb.setPixmap(self.d.thumb(ADV_THUMB))

    def _move_trim(self, layout, at: int = -1):
        eff = self.d.effects
        trim = eff.trim
        old = eff.trim_layout
        i = old.indexOf(trim)
        if i >= 0:
            take_out(old, i)
        if at < 0:
            layout.addWidget(trim, 1)
        else:
            layout.insertWidget(at, trim)
        eff.trim_layout = layout
        big = layout is self.trim_box
        trim.set_big(big)
        if big:
            self._fetch_fine()

    def _hook_part_times(self):
        """The banner's times follow the picked splice's edges as they're dragged."""
        wave = self.d.effects.trim.wave
        wave.spliced.connect(lambda: self._show_part(self.d.effects.part))

    def retrim(self):
        """set_sound made a new trim for another sound: it's already where the old one
        was; make it big and get its peaks."""
        eff = self.d.effects
        self._hook_part_times()
        self.splices.attach(eff.trim)
        self.splice_list.hook()
        self.show_thumb()
        if eff.trim_layout is self.trim_box:
            eff.trim.set_big(True)
            self._fetch_fine()

    # ------------------------------------------------------------------ sections
    def _show_count(self, n: int):
        i = SECTIONS.index("splices")
        text = _("Splices ({n})", n=n)
        if self.nav.tabText(i) != text:
            self.nav.setTabText(i, text)
            self.picker_box.setItemText(i, text)

    def section(self) -> str:
        return self._section

    def show_section(self, key: str):
        """Section `key` (SECTIONS) in the panel; the tabs and picker follow it."""
        if key not in SECTIONS:
            return
        i = SECTIONS.index(key)
        changed = key != self._section
        self._section = key
        if self.nav.currentIndex() != i:
            self.nav.blockSignals(True)
            self.nav.setCurrentIndex(i)
            self.nav.blockSignals(False)
        if self.picker_box.currentIndex() != i:
            self.picker_box.blockSignals(True)
            self.picker_box.setCurrentIndex(i)
            self.picker_box.blockSignals(False)
        self.stack.setCurrentIndex(i)
        self.fx_head_box.setVisible(key == "effects")
        if changed:
            self.section_changed.emit(key)

    def show_page(self, page: int):
        """The old three pages' numbers (Trim & speed 0, Effects 1, Equalizer 2), as
        EditDialog.show_tab asks for them."""
        if 0 <= page < len(OLD_PAGES):
            self.show_section(OLD_PAGES[page])

    def set_wide(self, wide: bool, force: bool = False):
        """Wide: tabs above the panel. Narrow (it would squeeze the panel): a
        labelled picker over the same panel. The section picked stays picked; focus
        on the tabs moves to the picker."""
        if wide == self.wide and not force:
            return
        had_focus = self.nav.hasFocus() or self.picker_box.hasFocus()
        self.wide = wide
        self.nav.setVisible(wide)
        self.pick_row.setVisible(not wide)
        self._fit_body()
        if had_focus:
            (self.nav if wide else self.picker_box).setFocus()

    def _fit_body(self):
        """The sections' card only as tall as its tallest section that doesn't scroll
        (Speed & loudness, Fades, Equalizer): the waveform gets the rest. Effects and
        Splices scroll in it."""
        need = 0
        width = self.stack.width()   # (a hidden page's own width is stale)
        for key in ("speed", "fades", "eq"):
            hl = self.holders[key]
            item = hl.itemAt(0) if hl.count() else None
            s = item.widget() if item is not None else None
            w = s.widget() if isinstance(s, QScrollArea) else None
            if w is not None:
                need = max(need, w.heightForWidth(width) if w.hasHeightForWidth()
                           else w.sizeHint().height())
        m = self._body_lay.contentsMargins()
        need += max(self.nav.sizeHint().height(), self.pick_row.sizeHint().height(),
                    self.fx_head_box.sizeHint().height()) + self._panel_lay.spacing()
        self.body.setMaximumHeight(max(BODY_MIN_H, need + m.top() + m.bottom() + 2))

    def settle(self):
        """The layout as it'll stay, before it's painted: the columns and the sections'
        height follow the panel's real width, which is only known once the window has its
        size. Left to the event loop, the waveform row was drawn and then moved."""
        for _i in range(6):
            before = self.editor.geometry(), self.body.geometry()
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.d.effects.set_two_cols(self.section_panel.width() >= TWO_COLS_PX)
            self._fit_body()
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            if before == (self.editor.geometry(), self.body.geometry()):
                break
        self._refit.stop()

    def fits(self, width: int) -> bool:
        """Room for tabs and effects actions."""
        return width >= WIDE_PX

    def eventFilter(self, obj, e):
        try:   # (nothing in a Qt override may raise)
            if ((obj is self.splices and e.type() == QEvent.Type.LayoutRequest)
                    or (obj is self.editor and e.type() == QEvent.Type.Resize)):
                self._fit_bar()   # (narrower, or a splice's Fade in / Fade out shown)
            elif obj is self.section_panel and e.type() == QEvent.Type.Resize:
                self.d.effects.set_two_cols(self.section_panel.width() >= TWO_COLS_PX)
                self._fit_body()
                self._refit.start()   # again once the columns have their new widths
        except Exception:  # noqa: BLE001
            pass
        return False

    def heightForWidth(self, width: int) -> int:
        """None: the window's scroll area would make the view as tall as its wrapped
        lines want (the Effects page), past the window, with a scroll bar of its
        own, though the sections scroll by themselves."""
        return -1

    def resizeEvent(self, e):
        super().resizeEvent(e)
        try:   # (nothing in a Qt override may raise)
            if self._pinned is not None and self._pinned != self.d.size():
                self._pinned = None   # the window changed size: the waveform shares again
                self.editor.setMinimumHeight(0)
                self.editor.setMaximumHeight(QWIDGETSIZE_MAX)
        except Exception:  # noqa: BLE001
            pass

    def _fit_bar(self):
        """Undo and Redo as their icons alone when the editor's button row
        doesn't fit with their words (their tooltips still say them)."""
        words = self._bar_words
        short = not words[0][0].text()
        need = self.bar.sizeHint().width()
        if short:   # what it needs with the words back
            need += sum(b.fontMetrics().horizontalAdvance(t) + 8 for b, t in words)
        lay = self.editor.layout()
        m = lay.contentsMargins() if lay is not None else None
        room = self.editor.width() - (m.left() + m.right() if m is not None else 0)
        if (need > room) != short:
            for b, t in words:
                b.setText("" if need > room else t)

    # ------------------------------------------------------------------ waveform
    def _zoom(self, factor: float | None):
        wave = self.d.effects.trim.wave
        wave.fit() if factor is None else wave.zoom(factor)

    def _fetch_fine(self):
        """The waveform's fine peaks, read on a worker (a big file's cache is slow)."""
        self._gen += 1
        gen, meta = self._gen, self.d.meta

        def work():
            try:
                peaks = original_peaks(meta, FINE_PEAKS)[0]
            except Exception:  # noqa: BLE001 - no cache yet: it keeps the coarse ones
                peaks = None
            busy.emit(self.fine_read, gen, peaks)
        threading.Thread(target=work, daemon=True, name="edit-waveform-fine").start()

    def _on_fine(self, gen: int, peaks):
        if gen == self._gen and peaks is not None and len(peaks):
            self.d.effects.trim.wave.set_fine(np.asarray(peaks, np.float32))

    def _pin_editor(self, banner: bool):
        """The banner about to show or hide: the waveform stays exactly as tall, the
        sections under it take that up (it jumped under the pointer on every click that
        selected or let go of a splice). Till the window changes size."""
        if self.isVisible() and self.part_bar.isHidden() == banner:
            self.editor.setFixedHeight(self.editor.height())
            self._pinned = self.d.size()

    def _show_part(self, i):
        """The banner over the sections while splice `i` is picked (None: hidden)."""
        wave = self.d.effects.trim.wave
        if i is None or not 0 <= i < len(wave.splices):
            self._pin_editor(False)
            self.part_bar.hide()
            return
        self.part_icon.setPixmap(icons.pixmap("scissors", 16, icons.resolve("accent_hi")))
        a, b = wave.splices[i]
        self.part_text.setText(_(
            "<b>{name}</b> ({start} to {end}): the settings below change only this part.",
            name=html.escape(wave.title(i)), start=soundfx.fmt_s(a), end=soundfx.fmt_s(b)))
        self._pin_editor(True)
        self.part_bar.show()

    # ------------------------------------------------------------------ effects
    def _pick_effect(self):
        if self.picker is None:
            self.picker = EffectPicker(self.d.effects, self, self._show_effect)
        self.picker.show_under(self.d.effects.add_effect)

    def _show_effect(self, etype: str):
        """The Effects section, scrolled to the card just turned on, its switch focused."""
        self.show_section("effects")
        row = self.d.effects.rows.get(etype)
        lay = self.d.effects.fx_page.layout()
        if row is not None and lay is not None and len(self._scrolls) > 1:
            lay.activate()   # (where the card is now, before scrolling to it)
            self._scrolls[1].ensureWidgetVisible(row, 0, 12)
            row.chk.setFocus(Qt.FocusReason.OtherFocusReason)
