"""After a guide finished without the sounds in a mic: the box that sets it up there and
then, or, with no mic plugged in, says where to do it later."""
from __future__ import annotations

from PySide6.QtWidgets import QDialog

from engine.mic import directmic, michelper
from soundboard.core.reports import usage
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs.modalframe import ModalDialog
from soundboard.i18n import _
from soundboard.features.setup.wizard.wizardkit import SMALL_W, rich, small_ask


def mic_later(win) -> QDialog:
    """After a guide finished without the sounds in a mic. The mic is there: a button that
    sets it up now, on the Setup tab, where its card says how it goes. It isn't: where to do
    it once it's plugged in (Settings → Audio). Returns the box (open)."""
    mic = win.cfg.mic_device
    state = directmic.status(mic)   # (kept from the guide: unplugged() goes by it)
    here = bool(mic) and not directmic.unplugged(mic)
    # kit's small modal, the same box as every short question (confirm)
    d = ModalDialog(win, _("Your sounds aren't in your mic yet"), mascot="bun", width=SMALL_W)
    d.setWindowTitle(_("One more step"))
    f = small_ask(d, _("Right now only you hear your sounds."))
    if here:
        repair = directmic.needs_repair(state)
        ask = michelper.will_ask()   # (the mic helper does it without Windows' prompt)
        if repair:
            rich(f, _("Onion Board was on your mic but needs a quick repair: <b>one click</b>, "
                      "and Windows asks for permission once.") if ask else
                 _("Onion Board was on your mic but needs a quick repair: <b>one click</b>."))
        else:
            rich(f, _("Press <b>Install driver</b>. Windows asks once: click <b>Yes</b>. Your "
                      "sound drops out for a second.") if ask else
                 _("Press <b>Install driver</b>. Your sound drops out for a second."))
        rich(f, _("Without the driver, your sounds won't go through to Discord or games."))
        go = f.add_button(_("Repair (one click)") if repair else _("Install driver"),
                          primary=True)

        def install():
            usage.used("mic-later-install")
            d.accept()
            win.tabs.setCurrentWidget(win.setup_page)   # (Windows' Yes, and how it went)
            win.micctl.attach_mic()
        go.clicked.connect(install)
    else:
        rich(f, _("When your mic is plugged in, go to <b>Settings → Audio</b> and press "
                  "<b>Install driver</b>. Without it, your sounds won't go through to "
                  "Discord or games."))
        go = f.add_button(_("Open Settings → Audio"), primary=True)
        go.clicked.connect(lambda: (d.accept(), win.setctl.open_audio("driver")))
    rich(f, _("New mic or headset later? Do it again for that one: the driver works "
              "on one mic at a time."), hint=here)
    icons.set_icon(go, "mic", "on_accent")
    f.add_button(_("Got it, later")).clicked.connect(d.reject)
    d.open()
    return d
