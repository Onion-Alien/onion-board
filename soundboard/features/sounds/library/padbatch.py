"""Picking several pads at once (Ctrl+click, Shift+click, Ctrl+A) and changing them
together: remove (one Undo brings them all back), colour, volume, fades, categories.

A pick is separate from the sound shown in the transport bar (MainWindow.current):
clicking a pad still plays it, and the pick stays until Esc, the bar's ✕, or the
picked pads are filtered out of view."""
from __future__ import annotations

import html
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QPointF, Qt
from PySide6.QtGui import (QActionGroup, QColor, QIcon, QKeySequence, QPainter, QPen,
                           QPixmap, QShortcut)
from PySide6.QtWidgets import (QApplication, QColorDialog, QDialog, QDoubleSpinBox, QFrame,
                               QHBoxLayout, QLabel, QMenu, QPushButton, QWidget)

from soundboard.sounds import library
from soundboard.core.community import achievements
from soundboard.core.reports import usage
from soundboard.sounds.library import MAX_FADE_S, PAD_COLORS, SoundMeta
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.kit.widgets import DropdownMenu
from soundboard.i18n import _, ngettext

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow


def swatch(color: str, size: int = 14) -> QIcon:
    """A round colour dot; ticked (a menu's current colour) it keeps its colour and
    gets a check mark on it, so the picked one still shows which colour it is."""
    def dot(ticked: bool) -> QPixmap:
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(1, 1, size - 2, size - 2)
        if ticked:
            ink = QColor(Qt.GlobalColor.black if QColor(color).lightnessF() > 0.6
                         else Qt.GlobalColor.white)
            pen = QPen(ink, max(1.6, size / 8))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline([QPointF(size * .3, size * .52), QPointF(size * .45, size * .67),
                            QPointF(size * .72, size * .36)])
        p.end()
        return pm
    icon = QIcon(dot(False))
    # QMenu draws a checked action's On icon in place of its tick
    icon.addPixmap(dot(True), QIcon.Mode.Normal, QIcon.State.On)
    icon.addPixmap(dot(True), QIcon.Mode.Active, QIcon.State.On)
    return icon


def fill_colour_menu(menu: QMenu, current: str | None, pick, none: bool = False):
    """The pad colours by name, the current one ticked (none for a mixed pick), then
    "Custom colour…" (a colour wheel; a custom current colour shows ticked above it).
    With `none`, a "No colour" item too (ticked when there's none). The Sounds menus
    share it: the bulk Colour menu and a category tab's."""
    from soundboard.features.sounds.editor.dialogs import COLOUR_NAMES
    group = QActionGroup(menu)
    group.setExclusive(True)
    cur = (current or "").lower()
    for c in PAD_COLORS:
        a = menu.addAction(swatch(c), COLOUR_NAMES.get(c, c), lambda c=c: pick(c))
        a.setCheckable(True)
        a.setChecked(c.lower() == cur)
        group.addAction(a)
    if current and cur not in {c.lower() for c in PAD_COLORS}:
        a = menu.addAction(swatch(current), _("Custom"), lambda: pick(current))
        a.setCheckable(True)
        a.setChecked(True)
        group.addAction(a)
    menu.addSeparator()

    def wheel():
        # runs once the menu has closed, so the dialog sits over the window
        c = QColorDialog.getColor(QColor(current or PAD_COLORS[0]),
                                  menu.parentWidget() or QApplication.activeWindow(),
                                  _("Pick a colour"))
        if c.isValid():
            usage.used("custom-colour")
            pick(c.name())
    menu.addAction(icons.icon("palette"), _("Custom colour…"), wheel)
    if none:
        a = menu.addAction(icons.icon("palette", checked_color="accent"), _("No colour"),
                           lambda: pick(""))
        a.setCheckable(True)
        a.setChecked(current == "")
        group.addAction(a)


def count(n: int) -> str:
    """"1 sound" / "3 sounds"."""
    return ngettext("{n} sound", "{n} sounds", n)


def ask_number(parent, title: str, label: str, value: float, lo: float, hi: float,
               step: float, *, decimals: int = 0) -> float | None:
    """One number on the shared small-modal card (like modalframe.ask_text): `label` above
    a spin box from `lo` to `hi`, then Apply and Cancel; Enter presses Apply. The number,
    or None on Cancel / Esc / ✕. A click outside doesn't lose what was typed."""
    from soundboard.ui.kit.dialogs.modals import keep_open
    dlg = modalframe.ModalDialog(parent, title)
    keep_open(dlg)
    lbl = dlg.frame.add_text(label)
    box = QDoubleSpinBox()   # (0 decimals: whole numbers)
    box.setDecimals(decimals)
    box.setRange(lo, hi)
    box.setSingleStep(step)
    box.setValue(value)
    box.selectAll()   # (typing replaces it, as in ask_text)
    box.setAccessibleName(label)
    box.setMinimumWidth(120)   # (a lone number box shrank to a stub)
    lbl.setBuddy(box)
    dlg.frame.add_widget(box)
    ok = dlg.frame.add_button(_("Apply"), primary=True)
    cancel = dlg.frame.add_button(_("Cancel"))
    ok.setDefault(True)
    ok.clicked.connect(dlg.accept)
    cancel.clicked.connect(dlg.reject)
    dlg.focus_first(box)
    dlg.yes_btn, dlg.no_btn = ok, cancel
    dlg.spin = box  # pyright: ignore[reportAttributeAccessIssue]  # (read by the tests' answerer)
    dlg.kind = "ask_number"
    modalframe._opened(dlg)   # (tests answer it like the kit's own helpers)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return box.value()


def fill_category_items(menu: QMenu, cfg, checked, tick: str = "accent"):
    """Add the categories to `menu`: a tick item each, or, for one with subcategories,
    a submenu that opens on hover with the category itself on top and its subcategories
    under it. `checked(tag)` says what is ticked. Returns ({action: tag}, {category:
    its submenu}); a submenu's title lights up when something inside it is ticked."""
    acts, submenus = {}, {}

    def tick_item(parent, label, tag):
        a = parent.addAction(icons.icon("tag", checked_color=tick),
                             label.replace("&", "&&"))   # a lone & is a shortcut marker
        a.setCheckable(True)
        a.setChecked(checked(tag))
        acts[a] = tag
    for c in cfg.categories:
        subs = cfg.subcategories.get(c, [])
        if not subs:
            tick_item(menu, c, c)
            continue
        sm = submenus[c] = menu.addMenu(icons.icon("tag", checked_color=tick),
                                        c.replace("&", "&&"))
        tick_item(sm, c, c)
        sm.addSeparator()
        tags = [library.sub_tag(c, s) for s in subs]
        for sub, tag in zip(subs, tags):
            tick_item(sm, sub, tag)
        title = sm.menuAction()
        title.setCheckable(True)
        title.setChecked(any(checked(t) for t in [c, *tags]))
    return acts, submenus


class PadSelection(QObject):
    """The picked pads of `mw`'s grid, and the "3 selected · …" bar under it."""

    def __init__(self, mw: MainWindow, keys_on: QWidget):
        super().__init__(mw)
        self.mw = mw
        self.picked: set[str] = set()
        self.anchor: str | None = None      # where a Shift+click range starts
        self.bar = self._build_bar()
        for seq, fn in ((QKeySequence.StandardKey.SelectAll, self.select_all),
                        (QKeySequence(Qt.Key.Key_Escape), self.clear),
                        (QKeySequence.StandardKey.Delete, self._delete_key)):
            sc = QShortcut(seq, keys_on)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

    # ------------------------------------------------------------------ the bar
    def _build_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("chip")
        h = QHBoxLayout(bar)
        h.setContentsMargins(10, 4, 4, 4)
        h.setSpacing(6)
        self.lbl = QLabel()
        h.addWidget(self.lbl, 1)
        for text, fn in ((_("Colour"), self._color_menu), (_("Volume"), self.ask_volume),
                         (_("Fades"), self.ask_fades), (_("Categories"), self._cats_menu)):
            b = QPushButton(text)
            b.setObjectName("small")
            b.clicked.connect(lambda __=False, b=b, fn=fn: fn(b))
            h.addWidget(b)
        rm = QPushButton(_("Remove"))
        rm.setObjectName("small")
        rm.setToolTip(_("Remove the picked sounds (Undo brings them back)"))
        icons.set_icon(rm, "trash", "danger_text", size=12)
        rm.clicked.connect(self.delete)
        h.addWidget(rm)
        x = QPushButton()
        x.setObjectName("chipstop")
        x.setToolTip(_("Clear the selection (Esc)"))
        x.setAccessibleName(_("Clear the selection"))
        x.setFixedSize(24, 24)
        icons.set_icon(x, "stop", size=10)
        x.clicked.connect(self.clear)
        h.addWidget(x)
        bar.hide()
        return bar

    def _refresh(self):
        n = len(self.picked)
        self.lbl.setText(_("{count} selected · Ctrl+click adds or removes one, Shift+click a "
                           "range", count=count(n)))
        self.bar.setVisible(n > 0)
        for sid, pad in self.mw.pads.items():
            on = sid in self.picked
            if pad.picked != on:
                pad.set_picked(on)

    # ------------------------------------------------------------------ picking
    def visible_order(self) -> list[str]:
        return [p.meta.id for p in self.mw.grid.pads if not p.property("filtered")]

    def sounds(self) -> list[SoundMeta]:
        """The picked sounds, in board order."""
        return [m for m in self.mw.cfg.sounds if m.id in self.picked]

    def on_pick(self, sid: str, shift: bool):
        """A Ctrl+click (toggle one) or Shift+click (the range from the last pick)."""
        order = self.visible_order()
        if shift and self.anchor in order and sid in order:
            a, b = sorted((order.index(self.anchor), order.index(sid)))
            self.picked |= set(order[a:b + 1])
        else:
            if sid in self.picked:
                self.picked.discard(sid)
            else:
                self.picked.add(sid)
            self.anchor = sid
        self._refresh()

    def select_all(self):
        self.picked = set(self.visible_order())
        self._refresh()

    def clear(self, *__):
        if self.picked:
            self.picked.clear()
            self.anchor = None
            self._refresh()

    def sync(self):
        """Forget picks that were removed or filtered out of view. (The window's fit gets here
        a dozen times a tab switch, and nearly always with nothing picked.)"""
        if not self.picked:
            return
        keep = set(self.visible_order())
        if self.picked - keep:
            self.picked &= keep
            self._refresh()

    # ------------------------------------------------------------------ actions
    def menu(self, pos):
        """Right-click on a picked pad: the actions for all of them."""
        n = len(self.picked)
        m = QMenu(self.mw)
        self._fill_colors(m.addMenu(swatch(PAD_COLORS[0]), _("Colour")))
        m.addAction(icons.icon("volume"), _("Volume"), self.ask_volume)
        m.addAction(icons.icon("wave"), _("Fade in / out"), self.ask_fades)
        self._fill_cats(m.addMenu(icons.icon("tag"), _("Categories")))
        m.addAction(icons.icon("folder"), _("Export"),
                    lambda: self.mw.impctl.export_sounds(
                        self.sounds(), count(n)))
        m.addSeparator()
        m.addAction(icons.icon("stop"), _("Clear selection"), self.clear)
        m.addAction(icons.icon("trash", "danger_text"), _("Remove {count}",
                                                          count=count(n)), self.delete)
        m.exec(pos)
        m.deleteLater()

    def _popup(self, button: QPushButton, fill):
        m = DropdownMenu(button)
        fill(m)
        m.exec(button.mapToGlobal(button.rect().bottomLeft()))
        m.deleteLater()

    def _color_menu(self, button):
        self._popup(button, self._fill_colors)

    def _cats_menu(self, button):
        self._popup(button, self._fill_cats)

    def _fill_colors(self, menu: QMenu):
        colors = {m.color for m in self.sounds()}
        fill_colour_menu(menu, next(iter(colors)) if len(colors) == 1 else None,
                         self.set_color)

    def _fill_cats(self, menu: QMenu):
        sounds = self.sounds()
        cfg = self.mw.cfg

        def all_in(name):
            return bool(sounds) and all(name in m.tags for m in sounds)
        for a, name in fill_category_items(menu, cfg, all_in, "text")[0].items():
            # all of them in it: takes them out; otherwise puts them all in
            a.triggered.connect(lambda __=False, name=name, out=all_in(name):
                                self.set_category(name, not out))
        if cfg.categories:
            menu.addSeparator()
        menu.addAction(icons.icon("plus"), _("New category"), self.new_category)
        if targets := [c for c in cfg.categories if c != cfg.category]:
            for title, icon, copy, to in (
                    (_("Move to category"), "folder", False, targets),
                    # a copy only goes where they aren't all yet
                    (_("Copy to category"), "copy", True,
                     [c for c in targets if not all_in(c)])):
                if not to:
                    continue
                sub = menu.addMenu(icons.icon(icon), title)
                for c in to:
                    sub.addAction(icons.icon("tag"), c.replace("&", "&&"),
                                  lambda __=False, c=c, copy=copy:
                                  self.mw.catctl.move_to_category(
                                      [x.id for x in self.sounds()], c, undo=not copy,
                                      copy=copy, everywhere=not copy))

    def _changed(self):
        for sid in self.picked:
            if sid in self.mw.pads:
                self.mw.pads[sid].update()
        self.mw._save_now()

    def _said(self, what: str):
        """Volume and fades don't show on the pads: say the change happened."""
        n = len(self.sounds())
        self.mw.toast(_("{what} on {count}", what=what, count=count(n)), "ok")

    def set_color(self, color: str):
        achievements.bump("recoloured", sum(1 for m in self.sounds() if m.color != color))
        for m in self.sounds():
            m.color = color
        self._changed()

    def set_volume(self, volume: float):
        volume = min(max(volume, 0.0), 2.0)
        for m in self.sounds():
            m.volume = volume
            self.mw.engine.set_gain(m.id, self.mw.gain_for(m))
        self._changed()
        self._said(_("✓ Volume {pct}%", pct=round(volume * 100)))

    def ask_volume(self, *__):
        sounds = self.sounds()
        if not sounds:
            return
        vols = {round(m.volume * 100) for m in sounds}
        start = vols.pop() if len(vols) == 1 else 100
        v = ask_number(self.mw, _("Volume"), _("Volume for {count} (%):",
                                                count=count(len(sounds))),
                       start, 0, 200, 5)
        if v is not None:
            self.set_volume(v / 100)

    def set_fades(self, fade_in: float | None, fade_out: float | None):
        for m in self.sounds():
            for which, v in (("in", fade_in), ("out", fade_out)):
                if v is not None:
                    library.set_fade(m, which, min(max(v, 0.0), MAX_FADE_S))
        self._changed()
        self._said(_("✓ Fades set"))

    def ask_fades(self, *__):
        sounds = self.sounds()
        if not sounds:
            return
        got = []
        for label, attr in ((_("Fade in"), "fade_in"), (_("Fade out"), "fade_out")):
            vals = {getattr(m, attr) for m in sounds}
            v = ask_number(
                self.mw, label, _("{label} for {count} (seconds, 0 = off):",
                                  label=label, count=count(len(sounds))),
                vals.pop() if len(vals) == 1 else 0.0, 0.0, MAX_FADE_S, 0.1, decimals=1)
            if v is None:
                return
            got.append(v)
        self.set_fades(*got)

    def set_category(self, name: str, on: bool):
        cat, sub = library.split_tag(name)
        if cat not in self.mw.cfg.categories or (
                sub and sub not in self.mw.cfg.subcategories.get(cat, [])):
            return
        for m in self.sounds():
            if on:
                for t in (cat, name):   # a subcategory's sound is in its category too
                    if t not in m.tags:
                        m.tags.append(t)
            elif sub:
                if name in m.tags:
                    m.tags.remove(name)
            else:   # out of a category is out of its subcategories too
                m.tags = [t for t in m.tags if library.split_tag(t)[0] != cat]
        n = len(self.sounds())
        self.mw._save_now()
        self.mw.catctl._fill_categories()
        self.mw.searchctl.apply_filter(self.mw.search.text())
        self.mw.toast(_("✓ Added {count} to {name}", count=count(n), name=html.escape(name)) if on
                      else _("Took {count} out of {name}", count=count(n), name=html.escape(name)))

    def new_category(self, *__):
        keep = set(self.picked)   # the new, empty category shows: that unpicks them
        name = self.mw.catctl.new_category()
        if not name:
            return
        self.picked = keep & {m.id for m in self.mw.cfg.sounds}
        self.set_category(name, True)
        self._refresh()

    def delete(self, *__):
        sids = [m.id for m in self.sounds()]
        if not sids or not self.mw.rmctl.ask_remove(sids):
            return
        self.picked.clear()
        self.anchor = None
        self._refresh()

    def _delete_key(self):
        """Delete: the picked pads, or else the pad the keyboard is on."""
        if self.picked:
            self.delete()
            return
        from soundboard.ui.kit.widgets import Pad
        f = self.mw.focusWidget()   # the window's, so it works before the window is active
        if isinstance(f, Pad):
            self.mw.rmctl.ask_remove([f.meta.id])
