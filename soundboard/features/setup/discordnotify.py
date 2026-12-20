"""Short-lived notification process for the Discord restore helper."""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger(__name__)
NOTIFY_S = 25.0      # notification lifetime (shown 15 s, hidden at 20)
VOICE_URL = "discord://-/settings/voice"   # opens Discord's Voice settings


def _notify(qapp):
    """The tray notification that Discord is still set for sounds; None if it can't."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QSystemTrayIcon

    from soundboard.i18n import _
    try:
        from soundboard.ui.kit.appearance.theme import app_icon
        tray = QSystemTrayIcon(app_icon(), parent=qapp)   # not a widget: no window
        tray.setToolTip("Onion Board")
        tray.messageClicked.connect(lambda: os.startfile(VOICE_URL))  # noqa: S606
        tray.show()
        tray.showMessage(
            _("Discord is still set up for sounds"),
            _("Onion Board turns its voice clean-up back on as soon as you close Discord. "
              "To talk clearly right now, click here and turn on Noise Suppression, Echo "
              "Cancellation and Automatic Gain Control."),
            QSystemTrayIcon.MessageIcon.Information, 15000)
        QTimer.singleShot(20000, tray.hide)
        return tray
    except Exception:  # noqa: BLE001 - no notification: still put it back
        log.warning("no notification", exc_info=True)
        return None


def show_notification(app_dir: Path) -> int:
    """`--discord-restore --notify`: show the notification, keep it up, end."""
    logging.basicConfig(filename=str(app_dir / "discord-notify.log"), filemode="w",
                        level=logging.INFO, format="%(asctime)s %(message)s")
    from soundboard import i18n
    i18n.startup(app_dir)
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    qapp = QApplication(sys.argv[:1])
    qapp.setQuitOnLastWindowClosed(False)
    tray = _notify(qapp)
    if tray is None:
        return 1
    QTimer.singleShot(int(NOTIFY_S * 1000), qapp.quit)
    qapp.exec()
    tray.hide()
    return 0
