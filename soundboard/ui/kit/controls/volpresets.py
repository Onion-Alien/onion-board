"""The volume pop-up: a ▾ beside *Sounds for others* (the Sounds tab) or *My mic*
or *My headphones* (the levels strip) opens a small card
with Quiet / Normal / Max and a box that takes an exact volume to two decimals
(0.50 %: the slider's whole percents stopped at 1 %, still too loud for one player).
Its two arrow buttons, the arrow keys and the mouse wheel over it (no click first)
step it: 0.1 % at a time under 10 %, 1 % from there up.
It sets the same volume as the slider it belongs to (`VolumeControl.set_value`).
A click outside it, Escape or the ▾ again closes it.

The title beside it opens it on a click, and for Sounds for others and My mic a
double-click renames it (`TitleRename`): any words of yours, kept in the config, with a reset
button beside the box to go back to the app's own words."""
from __future__ import annotations

import logging
import time

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QBoxLayout, QComboBox, QDialog,
                               QDoubleSpinBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.ui.kit import busy
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.controls.cutcombo import CutCombo
from soundboard.ui.kit.panels.panel import icon_button
from soundboard.ui.kit.panels.panelcontrols import VolumeControl
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.ui.kit.layout.responsive import touch

log = logging.getLogger(__name__)

TOP = 300.0   # % the box takes: as far as the slider goes


def presets() -> list[tuple[str, float]]:
    """(name, %) for each preset button."""
    return [(_("Quiet"), 50.0), (_("Normal"), 100.0), (_("Max"), TOP)]


NAME_MAX = 40       # letters a title of your own may have
COUNT_FROM = 30     # the box shows "31/40" from here on, so the limit is no surprise

FINE_BELOW = 10.0   # % under which a step is FINE, not 1 %
FINE = 0.1


class _ExactBox(QDoubleSpinBox):
    """0.00-300.00 %. A step (arrow, key, wheel) is FINE under FINE_BELOW %, 1 % above;
    the wheel works while the mouse is over it, focused or not."""

    def __init__(self):
        super().__init__()
        self.setObjectName("volexact")   # its text spans the box (themesheet.py)
        self.setFocusPolicy(Qt.FocusPolicy.WheelFocus)
        self._wheel = 0   # a touchpad's part-notches, kept until they add up to one

    def stepBy(self, steps: int):
        v = self.value()
        for _i in range(abs(steps)):
            up = steps > 0
            fine = v < FINE_BELOW or (v == FINE_BELOW and not up)
            v += (FINE if fine else 1.0) * (1 if up else -1)
            v = round(min(max(v, self.minimum()), self.maximum()), 2)
        self.setValue(v)

    def wheelEvent(self, e):
        self._wheel += e.angleDelta().y()
        notches = int(self._wheel / 120)
        if notches:
            self._wheel -= notches * 120
            self.stepBy(notches)
        e.accept()   # never scrolls what's under the pop-up


class TitleRename:
    """A bar title (*Sounds for others*) you can rename: a double-click puts a name box
    in its place, with a reset button beside it while the name is one of yours. Enter or
    a click away keeps what's typed (an empty box: the app's words again), Escape keeps
    the old name, the reset button goes back to the app's words. `save(name)` gets ""
    for the app's words. A single click runs `click`, once a double-click can't follow.

    The label's words are its "full_text" property too, the ones responsive.label_icon
    puts back when a narrow window gave it its icon instead. `instead()`, while it gives
    words, shows them in place of the name (My mic: *Mic muted*)."""

    def __init__(self, label: QLabel, default: str, name: str,
                 save: Callable[[str], None], click: Callable[[], None],
                 instead: Callable[[], str] | None = None):
        self.label, self.default, self.save, self.click = label, default, save, click
        self.instead = instead
        self.name = name.strip()[:NAME_MAX] if isinstance(name, str) else ""
        self.mixer_slot: tuple[QWidget, QWidget] | None = None
        self.edit: QLineEdit | None = None
        self.reset: QPushButton | None = None
        self.count: QLabel | None = None
        self._double_at = 0.0   # (the release after a double-click is no click)
        self._click_timer = QTimer(label)
        self._click_timer.setSingleShot(True)
        self._click_timer.timeout.connect(click)
        self.show_name()

    def shown(self) -> str:
        return self.name or self.default

    def show_name(self):
        text = (self.instead() if self.instead is not None else "") or self.shown()
        self.label.setProperty("full_text", text)
        self.label.setAccessibleName(text)
        if self.label.pixmap().isNull():   # (its icon, in a narrow window: words later)
            self.label.setText(text)
        touch(self.label)

    def mouse(self, ev) -> bool:
        """The label's mouse events (from an event filter): True when taken."""
        t = ev.type()
        if t == QEvent.Type.MouseButtonDblClick and ev.button() == Qt.MouseButton.LeftButton:
            self._click_timer.stop()
            self._double_at = time.monotonic()
            self.start()
            return True
        if t == QEvent.Type.MouseButtonRelease and ev.button() == Qt.MouseButton.LeftButton:
            if time.monotonic() - self._double_at > QApplication.doubleClickInterval() / 1000:
                # a click: unless a second one makes it a double-click
                self._click_timer.start(QApplication.doubleClickInterval())
            return True
        return False

    def _build(self):
        bar = self.label.parentWidget()
        lay = bar.layout() if bar is not None else None
        assert isinstance(lay, QBoxLayout)   # (a title in a row: the box goes beside it)
        at = lay.indexOf(self.label)
        e = self.edit = QLineEdit()
        e.setObjectName("inlinename")
        e.setMaxLength(NAME_MAX)
        e.setPlaceholderText(self.default)
        e.setAccessibleName(_("Name"))
        e.returnPressed.connect(lambda: self.finish(e.text()))
        e.installEventFilter(_EditKeys(self, e))
        c = self.count = QLabel(e)   # "38/40" at the box's end: past 40 nothing more goes in
        c.setObjectName("hint")
        c.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        c.hide()
        e.textChanged.connect(self._show_count)
        r = self.reset = icon_button("reload", _("Back to “{name}”", name=self.default),
                                     size=14)
        icons.recolor(r, "accent")   # (shown only while the name is your own)
        r.setFixedSize(24, 24)
        r.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # a click keeps the box's focus
        r.clicked.connect(lambda: self.finish(""))
        lay.insertWidget(at + 1, e)
        lay.insertWidget(at + 2, r)
        e.hide()
        r.hide()

    def start(self):
        if self.edit is None:
            self._build()
        e, r = self.edit, self.reset
        assert e is not None and r is not None
        e.setText(self.shown())   # selected: typing replaces it
        e.setFixedWidth(max(140, self.label.width() + 24))
        self._show_count()
        self.label.hide()
        e.show()
        r.setVisible(bool(self.name))
        # In a cramped mixer borrow the slider's space just for the edit.
        if self.mixer_slot is not None:
            mixer, slider = self.mixer_slot
            touch(e)
            if mixer.minimumSizeHint().width() > mixer.width():
                slider.hide()
        e.selectAll()
        e.setFocus(Qt.FocusReason.MouseFocusReason)

    def _show_count(self, *_a):
        e, c = self.edit, self.count
        if e is None or c is None:
            return
        n = len(e.text())
        if n <= COUNT_FROM:
            c.hide()
            e.setTextMargins(0, 0, 0, 0)
            return
        c.setText(f"{n}/{NAME_MAX}")
        tone = "warn" if n >= NAME_MAX else ""
        if c.property("tone") != tone:
            c.setProperty("tone", tone)
            c.style().unpolish(c)
            c.style().polish(c)
        c.adjustSize()
        c.move(e.width() - c.width() - 6, (e.height() - c.height()) // 2)
        e.setTextMargins(0, 0, c.width() + 4, 0)
        c.show()

    def finish(self, text: str | None):
        """None: as it was (Escape)."""
        e, r = self.edit, self.reset
        if e is None or r is None or not e.isVisible():
            return
        e.hide()
        r.hide()
        if self.mixer_slot is not None:
            self.mixer_slot[1].show()
        self.label.show()
        if text is not None:
            text = text.strip()[:NAME_MAX]
            self.name = "" if text == self.default else text
            self.save(self.name)
        self.show_name()


class _EditKeys(QObject):
    """Escape (and a click away) for TitleRename's box."""

    def __init__(self, owner: TitleRename, edit: QLineEdit):
        super().__init__(edit)
        self.owner = owner

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QEvent.Type.Resize:
            self.owner._show_count()   # (the counter sits at the box's end)
        if t == QEvent.Type.ShortcutOverride and ev.key() in (
                Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            ev.accept()   # the box's, not the window's shortcuts
            return True
        if t == QEvent.Type.KeyPress and ev.key() == Qt.Key.Key_Escape:
            self.owner.finish(None)
            return True
        if t == QEvent.Type.FocusOut and ev.reason() != Qt.FocusReason.PopupFocusReason:
            self.owner.finish(obj.text())
        return False


class VolumePresetsButton(QPushButton):
    """The ▾ that opens the pop-up for `vol`; `title` heads it (Sounds for others,
    My mic). `left`: its left edge on that widget's (My mic's, at the window's left
    edge: hung left of the ▾ it covered the tab rail), not its right edge on the ▾'s.
    `above`: it sits above that widget (the levels strip: above the ▾, it covered the
    strip's top edge)."""

    def __init__(self, vol: VolumeControl, title: str, left: QWidget | None = None,
                 above: QWidget | None = None):
        super().__init__()
        self.default = title
        self._left, self._above = left, above
        self._room = True   # off while the title is only its speaker icon (set_compact)
        self._titled = True   # off while the levels strip hides its titles (set_titled)
        self._title: QLabel | None = None
        self._icons: tuple[QWidget, ...] = ()   # (a click on these opens it too)
        self.rename: TitleRename | None = None
        self.vol = vol
        self._pop_built = False
        self._device_args: tuple | None = None   # attach_device's, until the pop-up is made
        self._dev_src: QComboBox | None = None
        self._dev_pick: Callable[[int], None] | None = None
        self._driver_status: Callable[[str | None], bool | None] | None = None
        self.setObjectName("iconbutton")
        self.setProperty("quiet", True)
        icons.set_icon(self, "fold_open", size=16)
        tip = _("Volume presets and an exact volume")
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setFixedSize(24, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hidden_at = 0.0

        self.clicked.connect(self._toggle)
        vol.changed.connect(lambda _g: self._show_value())

    # The pop-up's widgets, made on its first open (or the first time one is asked
    # for): most people never open it, and both bars have one (~22 widgets each)
    _POP_ATTRS = frozenset(("pop", "_pop_title", "buttons", "box", "up_btn", "down_btn",
                            "device_box", "driver_icon", "driver_lbl"))

    def __getattr__(self, name: str):
        if name in VolumePresetsButton._POP_ATTRS:
            try:
                built = object.__getattribute__(self, "_pop_built")
            except AttributeError:
                built = True
            if not built:
                self._build_pop()
                return object.__getattribute__(self, name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def _build_pop(self):
        if self._pop_built:
            return
        self._pop_built = True
        title = self.default
        self.device_box: QComboBox | None = None
        self.driver_icon: QLabel | None = None
        self.driver_lbl: QLabel | None = None
        self.pop = QDialog(self, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        fit.watch(self.pop)
        self.pop.setWindowTitle(title)
        self.pop.setProperty("popover", True)   # its edge (theme.py)
        self.pop.setObjectName("transport")
        self.pop.setStyleSheet("QDialog#transport { }")   # (styled whole, as Live controls)
        self.pop.installEventFilter(self)
        v = QVBoxLayout(self.pop)
        v.setContentsMargins(12, 10, 12, 12)
        v.setSpacing(8)

        heading = self._pop_title = QLabel(
            self.rename.shown() if self.rename is not None else title)
        heading.setStyleSheet("font-weight:700;")
        heading.setTextFormat(Qt.TextFormat.PlainText)   # (a name of yours, as typed)
        v.addWidget(heading)

        row = QHBoxLayout()
        row.setSpacing(4)
        self.buttons: list[tuple[QPushButton, float]] = []
        for name, pct in presets():
            b = QPushButton(f"{name}\n{pct:g}%")
            b.setObjectName("volpreset")
            b.setCheckable(True)
            b.setAutoDefault(False)   # Enter in the box: the box's number, not Quiet
            b.setMinimumWidth(64)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setAccessibleName(name)
            b.clicked.connect(lambda __=False, pct=pct: self._set(pct))
            self.buttons.append((b, pct))
            row.addWidget(b)
        v.addLayout(row)

        exact = QHBoxLayout()
        exact.setSpacing(6)
        lbl = QLabel(_("Exact"))
        lbl.setObjectName("muted")
        exact.addWidget(lbl)
        exact.addStretch(1)
        self.box = _ExactBox()
        self.box.setRange(0.0, TOP)
        self.box.setDecimals(2)
        self.box.setSingleStep(1.0)
        self.box.setSuffix("%")
        self.box.setKeyboardTracking(False)   # typed: counts on Enter or a pause
        self.box.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.box.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.box.setAccessibleName(_("Exact volume"))
        self.box.setMinimumWidth(84)
        self.box.valueChanged.connect(self._set)
        lbl.setBuddy(self.box)
        exact.addWidget(self.box)
        # the arrows as two buttons of their own: Qt's stacked pair inside the box
        # were each 7 px tall
        self.up_btn = self._arrow("fold_up", _("Louder"), 1)
        self.down_btn = self._arrow("fold_open", _("Quieter"), -1)
        exact.addWidget(self.up_btn)
        exact.addWidget(self.down_btn)
        v.addLayout(exact)

        if self._device_args is not None:
            self._add_device(*self._device_args)

    def attach_device(self, label: str, src: QComboBox,
                      pick: Callable[[int], None],
                      driver_status: Callable[[str | None], bool | None] | None = None):
        """A compact device picker at the bottom of the pop-up (mic input or speaker
        output), mirroring `src`. When `driver_status` is given (for My mic), a green
        or red icon + label shows whether Onion Board's driver is installed on the
        picked mic."""
        self._dev_src = src
        self._dev_pick = pick
        self._driver_status = driver_status
        self._device_args = (label, driver_status is not None)
        if self._pop_built:
            self._add_device(*self._device_args)

    def _add_device(self, label: str, driver: bool):
        lay = self.pop.layout()
        assert isinstance(lay, QVBoxLayout)

        sep = QFrame()
        sep.setObjectName("vsep")
        sep.setFixedHeight(1)
        lay.addWidget(sep)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        lbl = QLabel(label)
        lbl.setObjectName("hint")
        hdr.addWidget(lbl)
        hdr.addStretch(1)
        if driver:
            self.driver_icon = QLabel()
            self.driver_icon.setFixedSize(14, 14)
            self.driver_lbl = QLabel()
            self.driver_lbl.setObjectName("hint")
            hdr.addWidget(self.driver_icon)
            hdr.addWidget(self.driver_lbl)
        lay.addLayout(hdr)

        cb = self.device_box = CutCombo(whole_names=True)
        cb.setObjectName("voldevice")
        cb.setAccessibleName(label)
        cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        cb.setMinimumContentsLength(12)
        cb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        no_wheel(cb)
        cb.activated.connect(self._on_device_picked)
        lbl.setBuddy(cb)
        lay.addWidget(cb)

    def _sync_device(self):
        if not self._pop_built:
            return
        cb, src = self.device_box, self._dev_src
        if cb is None or src is None:
            return
        cb.blockSignals(True)
        items = [(src.itemText(i), src.itemData(i)) for i in range(src.count())]
        if items != [(cb.itemText(i), cb.itemData(i)) for i in range(cb.count())]:
            cb.clear()
            for text, data in items:
                cb.addItem(text, data)
        if src.placeholderText():
            cb.setPlaceholderText(src.placeholderText())
        if cb.currentIndex() != src.currentIndex():
            cb.setCurrentIndex(src.currentIndex())
        cb.view().setMinimumWidth(min(max(cb.view().sizeHintForColumn(0) + 32, 220), 360))
        cb.setToolTip(cb.currentText() or cb.placeholderText())
        busy.set_busy(cb, bool(src.property("busy")))
        cb.blockSignals(False)
        self._show_driver_status()

    def _show_driver_status(self):
        if (not self._pop_built or self._driver_status is None
                or self.driver_icon is None or self.driver_lbl is None):
            return
        cb = self.device_box
        name = cb.currentData() if cb is not None and cb.currentIndex() >= 0 else None
        ok = self._driver_status(name) if name else None
        if ok is None:
            self.driver_icon.hide()
            self.driver_lbl.hide()
            return
        self.driver_icon.show()
        self.driver_lbl.show()
        if ok:
            icons.set_label_icon(self.driver_icon, "check", "ok_text", 14)
            self.driver_lbl.setText(_("Driver installed"))
            tone = "ok"
        else:
            icons.set_label_icon(self.driver_icon, "close", "error_text", 14)
            self.driver_lbl.setText(_("Driver not installed"))
            tone = "error"
        if self.driver_lbl.property("tone") != tone:
            self.driver_lbl.setProperty("tone", tone)
            self.driver_lbl.style().unpolish(self.driver_lbl)
            self.driver_lbl.style().polish(self.driver_lbl)

    def _on_device_picked(self, index: int):
        if self._dev_pick is None:
            return
        self._dev_pick(index)
        self._sync_device()

    def attach_title(self, title: QLabel, name: str = "",
                     save: Callable[[str], None] | None = None,
                     icons: tuple[QWidget, ...] = (),
                     instead: Callable[[], str] | None = None):
        """The group's title opens it too: a narrower window hides this ▾ first
        (set_compact), then shrinks the title to its icon; either way the title is the
        way in (and `icons`, a click on them opens it as well). With a save callback, a
        double-click renames it (TitleRename): `name` is the one kept, "" for the app's words.
        `save(name)` keeps a new one; `instead`: TitleRename's."""
        if save is not None:
            self.rename = TitleRename(title, self.default, name, self._renamed(save),
                                      self._toggle, instead)
            if self._pop_built:
                self._pop_title.setText(self.rename.shown())
        else:
            icons = (title, *icons)
        self._title, self._icons = title, icons
        for w in (title, *icons):
            w.setCursor(Qt.CursorShape.PointingHandCursor)
            w.installEventFilter(self)

    def _renamed(self, save: Callable[[str], None]) -> Callable[[str], None]:
        def both(name: str):
            save(name)
            if self._pop_built:
                self._pop_title.setText(name or self.default)
        return both

    def set_compact(self, compact: bool):
        """No room for the ▾ (or room again): it goes (or comes back), before the title's
        words give way, so the bar is no wider than before it had one."""
        self._room = not compact
        group_shown = not self.vol.isHidden()
        super().setVisible(self._room and self._titled and group_shown)
        touch(self)   # the bar's layouts measure again (responsive.hide does the same)

    def set_titled(self, titled: bool):
        """The levels strip shows its titles' words (or not): My mic's ▾ goes with them,
        a ▾ beside a lone icon said nothing (the icon still opens it)."""
        self._titled = titled
        super().setVisible(self._room and titled and not self.vol.isHidden())

    def setVisible(self, visible: bool):
        # (responsive.hide shows and hides the volume group, this with it)
        super().setVisible(visible and self._room and self._titled)

    def _arrow(self, icon: str, tip: str, step: int) -> QPushButton:
        b = QPushButton()
        b.setObjectName("volstep")
        icons.set_icon(b, icon, size=14)
        b.setToolTip(tip)
        b.setAccessibleName(tip)
        b.setFixedSize(28, 28)
        b.setAutoDefault(False)
        b.setAutoRepeat(True)   # held down: keeps stepping
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda: self.box.stepBy(step))
        return b

    def _set(self, pct: float):
        log.info("%s volume: quick pick %g%%", self.default, pct)
        self.vol.set_value(pct / 100)   # the slider and its box follow; saved, applied
        self._show_value()

    def _show_value(self):
        if not self._pop_built:
            return
        pct = round(self.vol.value() * 100, 2)
        self.box.blockSignals(True)
        self.box.setValue(min(pct, TOP))
        self.box.blockSignals(False)
        for b, p in self.buttons:
            b.setChecked(abs(p - pct) < 0.005)

    def eventFilter(self, obj, ev):
        if self._pop_built and obj is self.pop and ev.type() == QEvent.Type.Hide:
            self._hidden_at = time.monotonic()
        elif obj is self._title and self.rename is not None and self.rename.mouse(ev):
            return True
        elif (obj in self._icons and ev.type() == QEvent.Type.MouseButtonRelease
              and ev.button() == Qt.MouseButton.LeftButton):
            self._toggle()
            return True
        return super().eventFilter(obj, ev)

    def _toggle(self):
        # a click on the ▾ while it's open closes it first (Qt does that on the press):
        # don't open it again on the release
        if time.monotonic() - self._hidden_at < 0.3:
            return
        self.open_pop()

    def open_pop(self):
        self._build_pop()
        self._show_value()
        self._sync_device()
        if (screen := fit.screen_of(self)) is not None:
            self.pop.setScreen(screen)
        lay = self.pop.layout()
        if lay is not None:
            lay.activate()
        self.pop.adjustSize()
        # beside the ▾, or the title (or its icon) while a narrow bar has no room for it
        at: QWidget = next((w for w in (self, self._title, *self._icons)
                            if w is not None and w.isVisible()), self)
        pos = at.mapToGlobal(QPoint(0, 0))
        top = (self._above.mapToGlobal(QPoint(0, 0)).y()
               if self._above is not None and self._above.isVisible() else pos.y())
        area = (QApplication.screenAt(pos) or fit.screen_of(self)
                or QApplication.primaryScreen()).availableGeometry()
        y = top - self.pop.height() - 4     # above the bar, unless there's no room
        if y < area.top():
            y = pos.y() + at.height() + 4
        y = max(area.top(), min(y, area.bottom() - self.pop.height() + 1))
        if self._left is not None and self._left.isVisible():
            x = self._left.mapToGlobal(QPoint(0, 0)).x()
        else:
            x = pos.x() + at.width() - self.pop.width()   # its right edge on the ▾'s
        x = max(area.left(), min(x, area.right() - self.pop.width() + 1))
        self.pop.move(x, y)
        self.pop.show()
        # the focus on the card, not left in the box with part of its words selected
        self.box.lineEdit().deselect()
        self.pop.setFocus(Qt.FocusReason.PopupFocusReason)
