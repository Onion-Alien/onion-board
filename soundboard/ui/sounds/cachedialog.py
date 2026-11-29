"""How much room the unpacked sounds may take (soundboard.sounds.cachelimit): the three
choices as one widget (`CacheChoice`, in Settings > General > Storage too) and the pop-up
that offers them once the cache passes cachelimit.BIG_BYTES (`ask`), with Bun leaning on
a suitcase stuffed with notes."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog, QHBoxLayout, QLabel,
                               QRadioButton, QSizePolicy, QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.sounds import cachelimit
from soundboard.ui.bun import bunacts
from soundboard.ui.kit import modalframe
from soundboard.ui.kit.wheelguard import no_wheel

BUN_H = 96   # Bun and his suitcase beside the pop-up's title


def gb_text(n: float) -> str:
    """"37.2 GB", "2 GB"."""
    return _("{n} GB", n=f"{n:.1f}".rstrip("0").rstrip("."))


class CacheChoice(QWidget):
    """Keep it fast / Lite (up to a size) / Off for long songs: radio buttons, each with
    its line of what it means. `changed(mode, cap_gb)` when the pick changes."""

    changed = Signal(str, int)

    def __init__(self, mode: str, cap_gb: int, parent=None):
        super().__init__(parent)
        # as wide as where it's put: its lines wrapped at their own short width
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        self.group = QButtonGroup(self)
        self.radios: dict[str, QRadioButton] = {}
        self.size_box = QComboBox()
        for gb in cachelimit.CAPS_GB:
            self.size_box.addItem(gb_text(gb), gb)
        i = self.size_box.findData(cap_gb if cap_gb in cachelimit.CAPS_GB
                                   else cachelimit.DEFAULT_CAP_GB)
        self.size_box.setCurrentIndex(i)
        self.size_box.setAccessibleName(_("Most space long songs may take"))
        no_wheel(self.size_box)
        rows = (
            ("fast", _("Keep it fast"),
             _("Every sound starts the moment you press it. Uses the most space.")),
            ("lite", _("Save space, up to"),
             _("Short sounds still start at once. Long songs you haven't played lately "
               "take a second to start.")),
            ("off", _("Off for long songs"),
             _("Uses the least space. Long songs take a second to start every time.")),
        )
        for key, text, hint in rows:
            r = QRadioButton(text)
            self.group.addButton(r)
            self.radios[key] = r
            if key == "lite":   # its size right after its name
                row = QHBoxLayout()
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(8)
                row.addWidget(r)
                row.addWidget(self.size_box)
                row.addStretch(1)
                v.addLayout(row)
            else:
                v.addWidget(r)
            h = QLabel(hint)
            h.setObjectName("hint")
            h.setWordWrap(True)
            h.setMinimumWidth(1)
            h.setContentsMargins(26, 0, 0, 6)   # under the button's text, not its dot
            v.addWidget(h)
        self.radios[mode if mode in self.radios else "fast"].setChecked(True)
        self.size_box.setEnabled(self.radios["lite"].isChecked())
        self.group.buttonToggled.connect(self._toggled)
        self.size_box.currentIndexChanged.connect(lambda _i: self._emit())

    def _toggled(self, _b, on: bool):
        if on:
            self.size_box.setEnabled(self.radios["lite"].isChecked())
            self._emit()

    def _emit(self):
        self.changed.emit(*self.value())

    def value(self) -> tuple[str, int]:
        mode = next((k for k, r in self.radios.items() if r.isChecked()), "fast")
        return mode, int(self.size_box.currentData())

    def set_value(self, mode: str, cap_gb: int):
        """Show `mode` and `cap_gb` without sending changed (Settings refreshed)."""
        self.blockSignals(True)
        self.group.blockSignals(True)
        self.size_box.blockSignals(True)
        try:
            self.radios[mode if mode in self.radios else "fast"].setChecked(True)
            i = self.size_box.findData(cap_gb)
            if i >= 0:
                self.size_box.setCurrentIndex(i)
            self.size_box.setEnabled(self.radios["lite"].isChecked())
        finally:
            self.size_box.blockSignals(False)
            self.group.blockSignals(False)
            self.blockSignals(False)


def dialog(parent, size: int) -> tuple[modalframe.ModalDialog, CacheChoice]:
    """The pop-up, not shown yet: Bun with his suitcase, what's going on, the choices
    (Lite picked to start with), [Save] [Ask me later]."""
    dlg = modalframe.ModalDialog(parent, _("Your sounds take a lot of space"), width=480)
    from soundboard.ui.kit.modals import keep_open
    keep_open(dlg)
    dlg.frame.set_picture(bunacts.ActBunny(bunacts.SUITCASE, height=BUN_H))
    dlg.frame.add_text(_(
        "Onion Board keeps a ready-to-play copy of each sound so it starts the moment you "
        "press it. Yours take {size} now. Your own sound files are never touched.",
        size=gb_text(size / 2**30)))
    choice = CacheChoice("lite", cachelimit.DEFAULT_CAP_GB)
    dlg.frame.add_widget(choice)
    later = QLabel(_("You can change this any time in Settings → General."))
    later.setObjectName("muted")
    later.setWordWrap(True)
    later.setMinimumWidth(1)
    later.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    dlg.frame.add_widget(later)
    save = dlg.frame.add_button(_("Save"), primary=True)
    ask = dlg.frame.add_button(_("Ask me later"))
    save.clicked.connect(dlg.accept)
    ask.clicked.connect(dlg.reject)
    dlg.focus_first(save)
    dlg.yes_btn, dlg.no_btn = save, ask
    dlg.kind = "cache"
    return dlg, choice


def ask(parent, size: int) -> tuple[str, int] | None:
    """Show the pop-up; the (mode, cap_gb) picked, or None for Ask me later / ✕."""
    dlg, choice = dialog(parent, size)
    modalframe._opened(dlg)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return choice.value()
