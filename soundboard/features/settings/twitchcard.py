"""Settings → Remote's Twitch card: *Connect Twitch* (soundboard.control.api.twitchlink signs in
with Twitch's device code), then what each channel point reward and each alert does (its
rows and dialogs: soundboard.features.settings.twitchrules) and the chat commands. The
rules it sets are the control API's own (soundboard.control.api.streamapi), so a bot or
/api/alerts sees the same ones."""
from __future__ import annotations

import html

from PySide6.QtCore import QEvent, QObject, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)
from shiboken6 import isValid as qt_valid

from soundboard.control.api import streamapi, twitchlink
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.online.services import twitch
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.wrapbutton import WrapCheck
from soundboard.ui.kit.panels.panel import hint_label
from soundboard.features.settings import _button_row
from soundboard.features.settings.twitchrules import (
    ChatDialog, ROW_MIN, RuleRows, alert_names, fit_rows, low_of)

class TwitchCard(QObject):
    """The card's parts and its answers to the link (a QObject owned by the card, so
    the link's signals stop reaching it when Settings closes)."""

    def __init__(self, page):
        pill = QLabel()
        pill.setObjectName("pill")
        card, cv = page._card(_("Twitch"), _(
            "Plays your sounds when viewers redeem channel points, cheer, follow, sub or "
            "raid, and lets chat use !sound. Onion Board talks to Twitch itself: no bot to "
            "set up."), icon="twitch", end=(pill,))
        super().__init__(card)
        self.page, self.mw, self.link = page, page.mw, page.mw.twitch
        self.card, self.pill = card, pill
        self.status = QLabel()
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        cv.addWidget(self.status)

        # not connected
        self.start = QWidget()
        sv = QVBoxLayout(self.start)
        sv.setContentsMargins(0, 0, 0, 0)
        row = _button_row()
        self.btn_connect = QPushButton(_("Connect Twitch"))
        self.btn_connect.setObjectName("primary")
        icons.set_icon(self.btn_connect, "twitch", "on_accent")
        row.addWidget(self.btn_connect)
        self._help_buttons(row)
        sv.addLayout(row)
        cv.addWidget(self.start)

        # signing in: the code
        self.signin = QWidget()
        gv = QVBoxLayout(self.signin)
        gv.setContentsMargins(0, 0, 0, 0)
        gv.setSpacing(8)
        self.code = QLabel()
        self.code.setObjectName("helptitle")
        gv.addWidget(self.code)
        hint = QLabel(_("Say yes to Onion Board on the Twitch page that opened. If it asks for "
                        "a code, type this one."))
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        gv.addWidget(hint)
        row = _button_row()
        self.btn_open = QPushButton(_("Open Twitch"))
        icons.set_icon(self.btn_open, "link")
        self.btn_copy = QPushButton(_("Copy code"))
        icons.set_icon(self.btn_copy, "copy")
        self.btn_cancel = QPushButton(_("Cancel"))
        self.btn_cancel.setProperty("quiet", True)
        for b in (self.btn_open, self.btn_copy, self.btn_cancel):
            row.addWidget(b)
        gv.addLayout(row)
        cv.addWidget(self.signin)

        # connected: what plays
        self.on = QWidget()
        self.on.setMinimumWidth(ROW_MIN)   # (else what the rows have now is its least)
        ov = QVBoxLayout(self.on)
        ov.setContentsMargins(0, 4, 0, 0)
        ov.setSpacing(8)
        head = QLabel(_("Channel points"))
        head.setObjectName("section")
        ov.addWidget(head)
        self.rewards_box = QGridLayout()
        self.reward_rows = RuleRows(card, self.mw, self.rewards_box, self._rules)
        ov.addLayout(self.rewards_box)
        self.no_rewards = QLabel(_("No channel point rewards yet. Twitch gives channel points "
                                   "to affiliates and partners; make rewards on your Twitch "
                                   "dashboard, then reload."))
        self.no_rewards.setObjectName("hint")
        self.no_rewards.setWordWrap(True)
        ov.addWidget(self.no_rewards)
        head = QLabel(_("Alerts"))
        head.setObjectName("section")
        ov.addWidget(head)
        self.alerts_box = QGridLayout()
        self.alert_rows = RuleRows(card, self.mw, self.alerts_box, self._rules)
        ov.addLayout(self.alerts_box)
        self.chat = WrapCheck(_("Chat commands: viewers can type !sound, !random and !sounds"))
        self.btn_rules = QPushButton(_("Chat rules"))
        icons.set_icon(self.btn_rules, "sliders")
        self.btn_rules.setProperty("quiet", True)
        self.btn_rules.setToolTip(_("Who may use each command, the waits, blocked words, "
                                    "and chat read aloud"))
        row = _button_row()
        row.addWidget(self.chat)
        row.addWidget(self.btn_rules)
        ov.addLayout(row)
        self.share = WrapCheck(_("Let the Onion Board developer see this channel's name"))
        self.share.setToolTip(_("Sent once a day with the usage count, only while you're "
                                "connected and Count me in is on, so the developer can see "
                                "who streams with Onion Board. Just the name. Untick to "
                                "stop."))
        ov.addWidget(self.share)
        row = _button_row()
        self.btn_reload = QPushButton(_("Reload rewards"))
        icons.set_icon(self.btn_reload, "reload")
        self.btn_reload.setProperty("quiet", True)
        self.btn_disconnect = QPushButton(_("Disconnect"))
        self.btn_disconnect.setObjectName("danger")
        self.btn_disconnect.setProperty("quiet", True)
        row.addWidget(self.btn_reload)
        self._help_buttons(row)
        row.addWidget(self.btn_disconnect)
        ov.addLayout(row)
        cv.addWidget(self.on)

        self.chat_dialog: ChatDialog | None = None
        self.btn_again: QPushButton | None = None   # the hype train row's Reconnect
        self._url = ""
        self.btn_connect.clicked.connect(self._connect)
        self.btn_open.clicked.connect(self._open)
        self.btn_copy.clicked.connect(self._copy)
        self.btn_cancel.clicked.connect(self._cancel)
        self.btn_reload.clicked.connect(self._reload)
        self.btn_disconnect.clicked.connect(self._disconnect)
        self.chat.toggled.connect(self._chat)
        self.btn_rules.clicked.connect(self._chat_rules)
        self.share.toggled.connect(self._share)
        self.link.changed.connect(self.refresh)
        self.link.code_ready.connect(self._code)
        self.link.login_done.connect(self._done)
        self.link.rewards_loaded.connect(self._reloaded)
        self.signing_in = False
        self.refresh()
        self.on.installEventFilter(self)

    # ------------------------------------------------------------------ help

    def _help_buttons(self, row) -> None:
        """The guide and the AI prompt, in both the connect row and the connected one."""
        guide = QPushButton(_("Twitch guide"))
        icons.set_icon(guide, "question")
        guide.setProperty("quiet", True)
        guide.setToolTip(_("How channel points, alerts and chat commands work, step by step"))
        guide.clicked.connect(self._guide)
        ai = QPushButton(_("Copy AI prompt"))
        icons.set_icon(ai, "copy")
        ai.setProperty("quiet", True)
        ai.setToolTip(_("A message for ChatGPT / Claude that explains the Twitch card "
                        "and lists your rewards and sounds, so it can help you set "
                        "it up"))
        ai.clicked.connect(lambda: self._copy_prompt(ai))
        row.addWidget(guide)
        row.addWidget(ai)

    def _guide(self):
        from soundboard.ui.kit.dialogs.crashdialog import free_dialog
        from soundboard.features.settings.twitchguide import TwitchGuide
        usage.used("twitch-guide")
        g = TwitchGuide(self.page.dlg, self.mw)
        g.exec()
        free_dialog(g)

    def _copy_prompt(self, btn):
        from soundboard.features.settings.twitchguide import copy_twitch_prompt
        copy_twitch_prompt(self.mw)
        usage.used("twitch-prompt-copied")
        busy.flash(btn, _("✓ Copied"))
        busy.toast(self.page.dlg, html.escape(_(
            "Copied. Paste it into ChatGPT, Claude or any AI chat and say what you want "
            "your stream to do.")), "ok")

    # ------------------------------------------------------------------ rows

    @property
    def reward_pickers(self) -> dict:
        """{a reward's title: its picker} (its own row, for any amount)."""
        return {key[1]: box for key, box in self.reward_rows.rows.items() if key[2] == 0}

    @property
    def alert_pickers(self) -> dict:
        return {key[0]: box for key, box in self.alert_rows.rows.items() if key[2] == 0}

    def _rules(self):
        """The rows for every reward and alert, and for every rule set some other way."""
        def bigger(kind, name, reward=""):
            want = " ".join(reward.split()).casefold()
            return [(kind, reward, low_of(r), _("{name}, from {amount}", name=name,
                                                amount=f"{low_of(r):g}"))
                    for r in rules.get(kind, []) if low_of(r) > 0
                    and streamapi.reward_of(r) == want]
        rules = streamapi.alert_rules(self.mw)
        titles = list(self.link.rewards)
        known = {" ".join(t.split()).casefold() for t in titles}
        for r in rules.get("redeem", []):   # for one gone (or renamed) on Twitch, or any
            if streamapi.reward_of(r) not in known:
                known.add(streamapi.reward_of(r))
                titles.append(str(r.get("reward") or ""))
        rows = []
        for t in titles:
            name = t or _("Any other reward")
            rows += [("redeem", t, 0.0, name), *bigger("redeem", name, t)]
        self.reward_rows.show_rows(rows)
        rows = []
        for kind, name in alert_names():
            rows += [(kind, "", 0.0, name), *bigger(kind, name)]
        self.alert_rows.show_rows(rows, {} if self.link.hype_trains
                                  else {"hype_train": self._ask_again()})
        self._fit()

    def _fit(self):
        fit_rows([self.reward_rows, self.alert_rows], self.on.width())

    def eventFilter(self, w, e):
        if w is self.on and e.type() == QEvent.Type.Resize:
            self._fit()
        return False

    def _ask_again(self) -> QWidget:
        """In place of the hype train's picker, for a sign-in from before it was asked for."""
        w = QWidget()
        w.setObjectName("modalrow")
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        self.btn_again = QPushButton(_("Reconnect"))
        self.btn_again.clicked.connect(self._connect_again)
        h.addWidget(self.btn_again)
        h.addWidget(hint_label(_("New: say yes on Twitch once more to use it.")), 1)
        return w

    def _connect_again(self):
        busy.set_busy(self.btn_again, True)
        self.link.login()

    def _chat_rules(self):
        self.chat_dialog = ChatDialog(self.card, self.mw)
        self.chat_dialog.finished.connect(self.chat_dialog.deleteLater)
        self.chat_dialog.open()

    # ------------------------------------------------------------------ state

    def refresh(self):
        link, cfg = self.link, self.mw.cfg
        connected = link.connected
        self.start.setVisible(not connected and not self.signing_in)
        self.signin.setVisible(self.signing_in)
        self.on.setVisible(connected and not self.signing_in)
        tone, words = "", ""
        if self.signing_in:
            tone, words = "muted", _("Signing in")
        elif connected and link.state == twitchlink.ON:
            tone, words = "ok", _("Connected")
        elif connected and link.state == twitchlink.PROBLEM:
            tone, words = "warn", _("Not connected")
        elif connected:
            tone, words = "muted", _("Connecting")
        self.pill.setVisible(bool(words))
        self.pill.setText(words)
        theme.set_tone(self.pill, tone)
        if connected and not self.signing_in:
            text = _("Signed in as {name}.", name=cfg.twitch_login or "?")
            if link.state == twitchlink.PROBLEM and link.message:
                text += " " + link.message
            if link.refused:
                text += " " + _("Twitch won't send some events to this channel: {events}.",
                                events=", ".join(link.refused))
            if link.reply_problem:
                text += " " + _("The last chat reply wasn't posted: {reason}",
                                reason=link.reply_problem)
            self.status.setText(text)
            theme.set_tone(self.status, "warn" if link.state == twitchlink.PROBLEM else "")
            self._rules()
            self.no_rewards.setVisible(not self.reward_rows.rows)
            self.chat.blockSignals(True)
            self.chat.setChecked(bool(streamapi.chat_rules(self.mw)["on"]))
            self.chat.blockSignals(False)
            self.share.blockSignals(True)
            self.share.setChecked(bool(cfg.twitch_share))
            self.share.blockSignals(False)
        elif not self.signing_in:
            # signed out by Twitch: say so here, there's no sign-in left to show it with
            lost = link.message if link.state == twitchlink.PROBLEM else ""
            self.status.setText(lost)
            theme.set_tone(self.status, "warn" if lost else "")
        self.status.setVisible(bool(self.status.text()))

    # ------------------------------------------------------------------ signing in

    def _connect(self):
        busy.set_busy(self.btn_connect, True)
        self.link.login()

    def _asked(self):
        """Twitch answered: the button that asked works again."""
        for b in (self.btn_connect, self.btn_again):
            if b is not None and qt_valid(b):
                busy.set_busy(b, False)

    def _code(self, code: str, url: str):
        self._asked()
        self.signing_in, self._url = True, url
        self.code.setText(code)
        self.status.setText("")
        self.refresh()
        self._open()

    def _open(self):
        if self._url.startswith("https://"):
            QDesktopServices.openUrl(QUrl(self._url))

    def _copy(self):
        QApplication.clipboard().setText(self.code.text())
        busy.flash(self.btn_copy, _("✓ Copied"))

    def _cancel(self):
        self.link.cancel_login()
        self.signing_in = False
        self.refresh()

    def _done(self, ok: bool, message: str):
        self._asked()
        self.signing_in = False
        self.refresh()
        if ok:
            busy.toast(self.page.dlg, html.escape(_("Connected to Twitch as {name}.",
                                                    name=message)), "ok")
        else:
            self.status.setText(message)
            theme.set_tone(self.status, "error")
            self.status.setVisible(True)

    def _reload(self):
        busy.set_busy(self.btn_reload, True)
        self.link.refresh_rewards()

    def _reloaded(self, problem: str):
        busy.set_busy(self.btn_reload, False)
        if problem:
            busy.toast(self.page.dlg, html.escape(problem), "error")
        else:
            busy.flash(self.btn_reload, _("✓ Done"))

    def _disconnect(self):
        name = self.mw.cfg.twitch_login
        self.link.disconnect()
        usage.used("twitch-disconnected")
        if qt_valid(self.page.dlg):
            busy.toast(self.page.dlg, html.escape(_("Disconnected from Twitch ({name}).",
                                                    name=name)), "ok")

    def _chat(self, on: bool):
        streamapi.set_chat_rules(self.mw, {"on": "1" if on else "0"})

    def _share(self, on: bool):
        self.mw.cfg.twitch_share = on
        self.mw._save_now()


def twitch_card(page):
    """The card, or None when this version can't sign in to Twitch."""
    if not twitch.offered() or getattr(page.mw, "twitch", None) is None:
        return None
    return TwitchCard(page).card
