"""Settings → Add-ons and About: the add-ons, the version, getting in touch and the
disclaimer."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from soundboard.core.reports import usage
from soundboard.i18n import _, ngettext
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.controls.wrapbutton import WrapButton
from soundboard.features.settings import Page, _button_row


# Plain words, not a contract: the LICENSE file is the real terms.
DISCLAIMER = _(
    "Onion Board is provided as is, with no warranty: use it at your own risk (the "
    "LICENSE file has the full terms). In plain words:"
    "<ul style='margin-left:-24px'>"
    "<li><b>Your sounds are on you.</b> Only add, play or stream sounds you're allowed "
    "to use: your own, ones you have permission for, or free-licence ones, and follow "
    "the rules of the sites you get them from. Free packs that link to a site (like "
    "Myinstants) download from that site, and those sounds belong to their owners.</li>"
    "<li><b>Recording people.</b> Instant replay and radio clips record what your PC "
    "plays. Some places need everyone's OK to record a call, so ask first.</li>"
    "<li><b>Voices.</b> Don't use the voice changer or text-to-speech to pretend to be "
    "a real person, to scam or to harass anyone.</li>"
    "<li><b>Games and servers.</b> Some servers and games don't allow soundboards or "
    "voice changers. Onion Board never changes a game's files or reads its memory, but whether a "
    "server is OK with it is their call, and your account.</li>"
    "<li><b>Your ears.</b> Keep an eye on the volume, yours and your friends'.</li>"
    "<li><b>Names.</b> Discord, YouTube, VB-Audio and every other product named here "
    "belong to their owners. Onion Board isn't affiliated with or endorsed by any of "
    "them.</li>"
    "<li><b>Other people's code.</b> Parts of Onion Board (Qt, yt-dlp and more) "
    "come under their own licenses; THIRD-PARTY-NOTICES.txt next to the app lists "
    "them.</li></ul>")


class ProblemsLine(QWidget):
    """"Onion Board hit 2 problems since it started. [See report]": quiet, and only
    when there were some (applog.recent()). A bug never pops up a window; this is
    where someone who wants to send one finds it. Checked each time it's shown."""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.text = QLabel()
        self.text.setObjectName("hint")
        self.text.setProperty("keepline", True)   # one line beside its button (settings.py)
        self.see = QPushButton(_("See report"))
        icons.set_icon(self.see, "warn")
        self.see.clicked.connect(self._see)
        lay.addWidget(self.text)
        lay.addWidget(self.see)
        lay.addStretch(1)
        self.refresh()

    def refresh(self):
        from soundboard.core.diagnostics import applog
        n = len(applog.recent())
        self.text.setText(ngettext("Onion Board hit {n} problem since it started.",
                                   "Onion Board hit {n} problems since it started.", n))
        # the children, not this: a hidden widget gets no showEvent to come back on
        self.text.setVisible(n > 0)
        self.see.setVisible(n > 0)

    def showEvent(self, e):
        self.refresh()
        super().showEvent(e)

    def _see(self):
        from soundboard.core.diagnostics import applog
        reps = applog.recent()
        if reps:
            applog.show(reps[-1], self.window())


class HelpPage(Page):
    """Settings → Add-ons and About."""

    def _help(self):
        w, v = self._page()
        col = QWidget()
        col.setMaximumWidth(self.dlg.ADDONS_W)
        cl = QVBoxLayout(col)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(12)
        cl.addWidget(self.dlg.addons._addons_card())
        row = QHBoxLayout()
        row.addWidget(col, 1)
        row.addStretch(0)
        v.addLayout(row)
        v.addStretch(1)
        return w

    # ------------------------------------------------------------------ about
    def _about(self):
        w, v = self._page()
        w.pair(v, self._about_card(), self._contact_card())
        v.addWidget(self._note_card())
        v.addWidget(self._disclaimer_card())
        v.addStretch(1)
        return w

    def _about_card(self):
        """The version (as the title bar shows it), and where the app and its licences
        live."""
        from soundboard.ui.kit.version import version_text
        from soundboard.core.upkeep.updates import REPO
        card, cv = self._card("Onion Board", icon="onion")
        ver = self.dlg.about_version = QLabel(_("Version {version}", version=version_text()))
        ver.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        cv.addWidget(ver)
        hint = QLabel(_("Free, with no ads and no account. Made by OnionAlien. Open source under "
                        "the GNU GPL v3: use it, change it and share it, as long as your version "
                        "stays open source too."))
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        cv.addWidget(hint)
        row = _button_row()
        row.addWidget(self._link_button(_("Website"), "https://onionalien.com/onionboard/",
                                        "browser"))
        row.addWidget(self._link_button(_("Source code"), f"https://github.com/{REPO}"))
        row.addWidget(self._link_button(_("Licenses"), f"https://github.com/{REPO}#license"))
        star = self.dlg.star_btn = self._link_button(_("Star Onion Board on GitHub"),
                                                     f"https://github.com/{REPO}", "star")
        star.clicked.connect(lambda: usage.used("github-star"))
        row.addWidget(star)
        cv.addLayout(row)
        return card

    def _contact_card(self):
        """Ways to reach us: the Discord in the browser, and the app's own forms."""
        from soundboard.core.community import feedback
        from soundboard.core.upkeep.updates import REPO
        card, cv = self._card(_("Get in touch"),
                              _("The Discord is where to chat, ask for help and hear about new "
                                "versions. The feedback form needs no account. Found a security "
                                "problem? Report it privately on GitHub, not in a public issue."),
                              icon="speech")
        row = _button_row()
        discord = self._link_button(_("Join the Discord"), feedback.DISCORD_URL, "discord",
                                    primary=True)
        row.addWidget(discord)
        send = WrapButton(_("Send feedback"))
        icons.set_icon(send, "edit")
        send.clicked.connect(self._ask_feedback)
        row.addWidget(send)
        bug = WrapButton(_("Report a problem"))
        icons.set_icon(bug, "warn")
        bug.clicked.connect(self._ask_report)
        row.addWidget(bug)
        self.dlg.discord_btn, self.dlg.feedback_btn, self.dlg.problem_btn = discord, send, bug
        row.addWidget(self._link_button(
            _("Report a security issue"), f"https://github.com/{REPO}/security/advisories/new",
            "shield"))
        cv.addLayout(row)
        cv.addWidget(ProblemsLine(card))
        return card

    def _disclaimer_card(self):
        card, cv = self._card(_("The boring bit"), icon="info")
        text = QLabel(DISCLAIMER)
        text.setObjectName("hint")
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.RichText)
        cv.addWidget(text)
        return card

    def _ask_feedback(self):
        """*Send feedback*: "What would you improve?" (ui/kit/dialogs/feedbackdialog.py)."""
        from soundboard.ui.kit.dialogs import feedbackdialog
        self.dlg.feedback_box = feedbackdialog.ask(self.mw.cfg, self.dlg)

    def _ask_report(self):
        """*Report a problem* (ui/kit/dialogs/reportdialog.py)."""
        from soundboard.ui.kit.dialogs import reportdialog
        self.dlg.report_box = reportdialog.ask(self.mw.cfg, self.dlg)
