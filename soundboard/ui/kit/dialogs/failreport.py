""""Didn't work? Send us a report": the button under a mic failure (the setup guide's mic
test, the mic effect's set-up), so people tell us before they give up.

A click opens *Report a problem* (reportdialog.py) with the short error code; the mic's name
goes only with the log. Nothing is sent until they press Send there."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons


def mode_of(route: str) -> str:
    """The report's `mode`: "cable" on the virtual cable, else "direct" (straight into the
    mic, the default, also before it's picked)."""
    return "cable" if route == "cable" else "direct"


class FailReport(QWidget):
    """The report button. `details()` gives {"mic", "mode", "err"} at click time.
    Hidden until `set_failed(True)`."""

    def __init__(self, details: Callable[[], dict], cfg, parent: QWidget | None = None):
        super().__init__(parent)
        self._details, self._cfg = details, cfg
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.btn_report = QPushButton(_("Didn't work? Send us a report"))
        icons.set_icon(self.btn_report, "speech")
        self.btn_report.clicked.connect(self.ask)
        self.btn_report.setProperty("quiet", True)
        self.btn_report.setAutoDefault(False)   # (Enter stays the guide's Next)
        row.addWidget(self.btn_report)
        row.addStretch(1)
        self.hide()

    def set_failed(self, failed: bool):
        self.setVisible(failed)

    def ask(self):
        from soundboard.ui.kit.dialogs import reportdialog
        d = self._details()
        self.box = reportdialog.ask(
            self._cfg, self, kind="micfail",
            about=_("My mic didn't work ({code})", code=d.get("err") or "mic"),
            extra=f"Mic that failed: {d.get('mic') or '-'}\nMode: {d.get('mode') or 'direct'}")
