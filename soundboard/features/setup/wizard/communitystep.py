"""The setup guide's very last page on the first launch: come and join us on Discord. One big
button; Finish is right there for everyone else. Mixed into SetupWizard."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from soundboard.core.community import feedback
from soundboard.core.reports import usage
from soundboard.features.setup.wizard.wizardkit import (BUN_H, BUN_PAD, HEADER_GAP, TITLE_CSS,
                                                        WizardStep, _card, _header, _label)
from soundboard.i18n import _
from soundboard.ui.bun.alive.bunnywidget import BunnyWidget
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons

LOGO = 72   # Discord's mark on the card


class CommunityStep(WizardStep):
    """SetupWizard's "Join us on Discord" page."""

    joined = False   # the button was pressed: Finish is the main button again

    def _page_community(self) -> QWidget:
        p = QWidget()
        v = QVBoxLayout(p)
        v.addLayout(_header(_("One last thing"),
                            _label(_("Onion Board is made with the people who use it. Come and "
                                     "join us.")),
                            BunnyWidget("star", celebrate=True, height=BUN_H, pad=BUN_PAD)))
        v.addSpacing(HEADER_GAP)
        card, cl = _card(margins=28, spacing=12)
        mark = QLabel()
        icons.set_label_icon(mark, "discord", "accent", LOGO)
        cl.addWidget(mark, 0, Qt.AlignmentFlag.AlignHCenter)
        title = _label(_("Join us on Discord"), TITLE_CSS)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        cl.addWidget(title)
        words = _label(_("Get help from real people, swap sounds, hear about new versions first "
                         "and help decide what we build next."))
        words.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        cl.addWidget(words)
        cl.addSpacing(4)
        self.btn_discord_join = QPushButton(_("Join the Discord"))
        self.btn_discord_join.setObjectName("primary")
        self.btn_discord_join.setProperty("guide", True)   # as big as Next
        self.btn_discord_join.setAutoDefault(False)        # (Enter is Finish)
        icons.set_icon(self.btn_discord_join, "discord", "on_accent", size=20)
        self.btn_discord_join.clicked.connect(self.join_discord)
        cl.addWidget(self.btn_discord_join, 0, Qt.AlignmentFlag.AlignHCenter)
        v.addWidget(card)
        v.addStretch(1)
        return p

    def join_discord(self):
        if busy.open_url(feedback.DISCORD_URL, window=self,
                         failed=_("Couldn't open your browser. The page is")):
            usage.used("setup-discord-join")
            self.joined = True
            self._update_next()
