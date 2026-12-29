"""The picked mic is one another app makes (Voicemod's, Krisp's, Steam's...), where Onion
Board doesn't always work, or a real one of a brand whose driver doesn't run mic effects
(Focusrite), where it almost never does: which app or brand, and the ways on."""
from __future__ import annotations

import html
from collections.abc import Callable, Sequence

from PySide6.QtWidgets import QComboBox, QPushButton

from engine.mic import directmic
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.ui.kit.dialogs.modalframe import ModalDialog
from soundboard.features.setup.wizard.wizardkit import SMALL_W, rich, small_ask


class VirtualMicBox(ModalDialog):
    def __init__(self, parent, app: str, mic: str, real: Sequence[str]):
        super().__init__(parent, _("{app}'s mic might not work", app=app),
                         mascot="bun", width=SMALL_W)
        self.setObjectName("virtualmicbox")
        f = small_ask(self)
        words = {"app": html.escape(app), "mic": html.escape(mic)}
        rich(f, _("<b>{mic}</b> is made by {app}. Windows doesn't always run Onion Board "
                  "inside it.", **words))
        self.mic_box: QComboBox | None = None
        if real:
            rich(f, _("<b>Best fix:</b> use your real mic here, and pick the same one in "
                      "Discord and your games."))
            self.mic_box = QComboBox()
            self.mic_box.setAccessibleName(_("Your mic"))
            for name in real:
                self.mic_box.addItem(name, name)
            f.add_widget(self.mic_box)
        rich(f, _("Quit {app} or turn its mic off in Windows, then try again.",
                  **words))
        rich(f, _("Trying anyway often works. If it doesn't, it takes about 2 minutes and cuts "
                  "your PC's sound a few times."), hint=True)
        self.mic_button: QPushButton | None = None
        if real:
            self.mic_button = f.add_button(_("Use my real mic"), primary=True)
        self.again_button = f.add_button(_("Try again"), primary=not real)
        self.anyway_button = f.add_button(_("Try anyway"))
        self.cable_button = f.add_button(_("Use the cable"), left=True)
        self.focus_first(self.mic_button or self.again_button)


class DriverMicBox(ModalDialog):
    """A real mic of `brand` (directmic.blocking_driver): the cable first."""

    def __init__(self, parent, brand: str):
        super().__init__(parent, _("{app}'s mic probably won't work", app=brand),
                         mascot="bun", width=SMALL_W)
        self.setObjectName("drivermicbox")
        f = small_ask(self)
        rich(f, html.escape(directmic.driver_mic(brand), quote=False))
        rich(f, _("Trying anyway can take 2 minutes, cuts your PC's sound a few times and "
                  "usually fails."), hint=True)
        self.cable_button = f.add_button(_("Use the cable"), primary=True)
        self.anyway_button = f.add_button(_("Try anyway"))
        self.focus_first(self.cable_button)


def ask_driver(parent, brand: str, *, anyway: Callable[[], None],
               cable: Callable[[], None]) -> DriverMicBox:
    """Open the box for a mic of `brand`. Runs what was picked. Returns it, open."""
    d = DriverMicBox(parent, brand)
    usage.used("driver-mic-warning")

    def choose(key: str, action: Callable[[], None]):
        usage.used(key)
        d.accept()
        action()

    d.cable_button.clicked.connect(lambda: choose("driver-mic-use-cable", cable))
    d.anyway_button.clicked.connect(lambda: choose("driver-mic-try-anyway", anyway))
    d.finished.connect(d.deleteLater)
    d.open()
    return d


def ask(parent, app: str, mic: str, real: Sequence[str], *, use_mic: Callable[[str], None],
        again: Callable[[], None], anyway: Callable[[], None],
        cable: Callable[[], None]) -> VirtualMicBox:
    """Open the box: `mic` is made by `app`, `real` are the real mics there are. Runs
    what was picked (`use_mic` with the real mic's name). Returns it, open."""
    d = VirtualMicBox(parent, app, mic, real)
    usage.used("virtual-mic-warning")

    def picked():
        name = d.mic_box.currentData() if d.mic_box is not None else ""
        usage.used("virtual-mic-use-real")
        d.accept()
        use_mic(name)

    def choose(key: str, action: Callable[[], None]):
        usage.used(key)
        d.accept()
        action()

    if d.mic_button is not None:
        d.mic_button.clicked.connect(picked)
    d.again_button.clicked.connect(lambda: choose("virtual-mic-retry", again))
    d.anyway_button.clicked.connect(lambda: choose("virtual-mic-try-anyway", anyway))
    d.cable_button.clicked.connect(lambda: choose("virtual-mic-use-cable", cable))
    d.finished.connect(d.deleteLater)
    d.open()
    return d
