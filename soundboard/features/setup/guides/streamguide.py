"""Remote control for streamers, the easy way: a step-by-step guide to wiring a
Stream Deck, channel points and chat commands to the control API (soundboard.control.api.remote),
with the links ready to copy, and a ready-made message for an AI assistant (ChatGPT,
Claude, …) that knows the API, the port and the person's own sounds, so it can walk
them through whatever tools they use.
"""
from __future__ import annotations

import html
from collections.abc import Callable
from urllib.parse import quote

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel,
                               QPushButton)

from soundboard.control.api import remote
from soundboard.control.api.remoteprompt import STREAM_DECK_PLUGIN, TAURILANZI
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit import busy, copying
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.layout.steadyscroll import sided
from soundboard.ui.kit.visuals import icons
from soundboard.features.setup.wizard.wizardkit import (
    GUIDE_W, actions, aligned, framed, indent, rich,
                                           scrolled_steps)
from soundboard.i18n import _


def link(cfg, action: str, query: str = "") -> str:
    """A ready-to-paste URL for one endpoint, with the key in it."""
    sep = "&" if query else ""
    return (f"http://{remote.HOST}:{cfg.api_port}/api/{action}?{query}{sep}"
            f"token={cfg.api_token}")


def copy_prompt(mw, with_key: bool, btn: QPushButton, say: Callable[[str], object]) -> None:
    """Put the AI setup prompt on the clipboard. `say(text)` gets what to say about it."""
    cfg = mw.cfg
    token = cfg.api_token if with_key and cfg.api_enabled else ""
    voices = remote.voice_names(mw) if mw.tabctl.tab_on("voice") else None
    if token:
        said = _("Copied, with your key in it. Paste it into ChatGPT, Claude or any AI "
                 "chat and say which tools you use.")
    else:
        said = _("Copied (without your key: the AI will tell you where it goes). Paste it into "
                 "ChatGPT, Claude or any AI chat and say which tools you use.")

    def done():
        say(said)
        busy.flash(btn, _("✓ Copied"))
    copying.copy_text(remote.setup_prompt(cfg, cfg.api_port, token, voices), btn, done, btn=btn)


class StreamerGuide(QDialog):
    """Remote control in plain words, for someone who has never used an API."""

    def __init__(self, parent, mw):
        super().__init__(parent)
        fit.watch(self)
        self.mw = mw
        self.setWindowTitle(_("Streamer guide: play sounds from your Stream Deck and chat"))
        self.setFixedWidth(GUIDE_W)
        f = framed(self, _("Streamer guide"))
        rich(f, _(
            "Remote control lets your other stream tools press Onion Board's buttons for "
            "you: a <b>Stream Deck</b> key, a <b>channel point</b> reward, a <b>!command</b> "
            "in chat. Stream Deck and Twitch need no links; for anything else, each button is "
            "just a link."))

        ok = theme.status("ok")
        items = [
            _("<b>Turn it on.</b> Click <b>Turn it on</b> below (or tick <i>Enable remote "
              "control</i> in Settings → Remote). Onion Board has to be open (the tray is "
              "fine)."),
            _("<b>Test it.</b> Click <b>Random sound</b> below to copy its link, paste it "
              "into your web browser's address bar and press Enter. You hear a random sound "
              "and the page shows <span style='color:{ok_colour}'>\"playing\"</span>. It "
              "works!", ok_colour=ok),
            _("<b>A Stream Deck key.</b> Get the <a href='{url}'>Onion Board plugin for "
              "Stream Deck</a> and double-click the file: Stream Deck installs it. Then drag "
              "<b>Onion Board → Play sound</b> onto a key and pick a sound from its list. "
              "Nothing to copy: the key takes the sound's colour and lights up while it "
              "plays. There are keys for much more: stop all, a random sound, switches (Live / "
              "Muted, your mic, the voice changer…), one voice, a spoken line, effects, the "
              "radio, a program's sound, pages that fill up with your pads by themselves, and "
              "dials on a Stream Deck +.", url=STREAM_DECK_PLUGIN),
            _("<b>An Ulanzi deck key.</b> The same plugin file works in <a href='{url}'>"
              "Taurilanzi</a>, a free app for the Ulanzi D200 and D200X (not made by us). "
              "There, click <b>Install plugin → Install by hand → Install from a file</b> and "
              "pick the file. Then click an empty key and choose <b>Onion Board → Play "
              "sound</b>. Ulanzi's own app, Ulanzi Studio, can't open it.", url=TAURILANZI),
            _("<b>Twitch: channel points, alerts and chat commands.</b> In Settings → Remote, "
              "click <b>Connect Twitch</b> and say yes on the page that opens. Then pick a sound "
              "for each reward, follow, sub, cheer and raid, and tick chat commands for "
              "<b>!sound</b>. No bot needed."),
            _("<b>Other buttons and tools</b> (Touch Portal, Loupedeck, a Stream Deck without "
              "the plugin): use a link. Pick a sound below, click <b>Copy</b> and paste it "
              "into the tool's <i>website</i> or <i>web request</i> action. In Stream Deck "
              "that's <b>System → Website</b>, with <b>GET request in background</b> ticked "
              "so no browser window opens."),
            _("<b>YouTube and Kick chat.</b> Get the free <b>Streamer.bot</b>. Under "
              "<b>Actions</b>, add an action, then right-click → <b>Core → Network → Fetch "
              "URL</b> and paste a link. Under <b>Triggers</b> pick what sets it off, such as a "
              "chat command. SAMMI and Mix It Up work the same way: look for their <i>HTTP / "
              "web request</i> action."),
            _("<b>A panic button.</b> Make a key with the <b>Panic mute</b> link (on a Stream "
              "Deck: <b>Switch → Live / Muted</b>): one press and others hear none of your "
              "sounds; press it again to go live. Your plain mic still goes out, unless a voice "
              "changer is on or Send my mic is off. <b>Stop all</b> just stops the sounds."),
            _("<b>More than sounds.</b> A link can also switch your voice changer straight "
              "to a voice, say a typed line in the computer voice (a channel point reward "
              "that reads out what the viewer wrote), play a whole category in a row, "
              "make every sound fast or echoey, pick a sound mode or play the radio. "
              "<b>Copy AI prompt</b> has the whole list."),
            _("<b>Let your stream hear the sounds.</b> Setup → Speakers and headphones → "
              "<b>Also play on</b>: add a device set to <b>Clean, for streaming</b>, then add "
              "that device in OBS: Sources → + → "
              "<i>Audio Output Capture</i> (for a virtual cable: an <i>Audio Input "
              "Capture</i> of its Output end). Your sounds get their own volume slider in "
              "OBS. No virtual cable? Setup → Your mic → <b>Nobody</b>: only you and your "
              "streaming device hear them."),
            _("<b>Keep the key secret.</b> Every link holds your key. Don't show it on "
              "stream or paste it into chat. If it leaks, click <b>New key</b> in Settings → "
              "Remote: the old links stop working and you paste the new ones."),
        ]
        # the long steps scroll, between the intro and the links to copy
        rows, col = scrolled_steps(f, *(
            # links in the theme's colour (Qt's default blue is unreadable on dark themes)
            t.replace("<a href=", f"<a style='color:{theme.T['accent_link']}' href=")
            for t in items))
        for r in rows:
            r.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                           | Qt.TextInteractionFlag.LinksAccessibleByMouse)
            r.text.linkActivated.connect(lambda url: busy.open_url(url, window=self))
        stuck = QLabel(_(
            "Stuck, or want something fancier (a key per category, a random sound for "
            "every new follower, AutoHotkey)? Click <b>Copy AI prompt</b> and paste it "
            "into ChatGPT or Claude: it knows how Onion Board's links work and which "
            "sounds you have, and walks you through it."))
        stuck.setObjectName("hint")
        stuck.setTextFormat(Qt.TextFormat.RichText)
        stuck.setWordWrap(True)
        stuck.setContentsMargins(sided(f, indent(f), 0, 0, 0))
        col.addWidget(stuck)

        # the links, ready to copy
        self.state = QLabel("")
        self.state.setObjectName("hint")
        self.state.setWordWrap(True)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_on = QPushButton(_("Turn it on"))
        self.btn_on.setObjectName("primary")
        self.btn_on.clicked.connect(self.turn_on)
        row.addWidget(self.btn_on)
        self.sound = QComboBox()
        self.sound.setAccessibleName(_("Sound to copy a link for"))
        self.sound.addItems([m.name for m in mw.cfg.sounds])
        self.sound.setMinimumWidth(180)
        row.addWidget(self.sound)
        self.btn_play = QPushButton(_("Copy"))
        icons.set_icon(self.btn_play, "copy")
        self.btn_play.setToolTip(_("Copy the link that plays this sound"))
        self.btn_play.clicked.connect(
            lambda: self._copy(self.btn_play, "play",
                               "name=" + quote(self.sound.currentText())))
        row.addWidget(self.btn_play)
        row.addStretch(1)
        aligned(f, row)
        self.link_btns = [self.btn_play]
        more = []   # the other links, then the AI prompt: wrapping when the words are long
        for text, action, query, tip in (
                (_("Random sound"), "random", "category=", _("Plays any of your sounds")),
                (_("Stop all"), "stop", "", _("Stops every sound")),
                (_("Panic mute"), "live", "on=toggle",
                 _("Muted / live: while muted nobody hears your sounds (your mic still goes out "
                   "unless a voice changer is on or Send my mic is off)"))):
            b = QPushButton(text)
            icons.set_icon(b, "link")   # (each copies a link; one height with the AI one)
            b.setToolTip(_("Copy the link: {tip}", tip=tip))
            b.clicked.connect(lambda __=False, b=b, a=action, q=query: self._copy(b, a, q))
            more.append(b)
            self.link_btns.append(b)
        ai = QPushButton(_("Copy AI prompt"))
        icons.set_icon(ai, "copy")
        ai.setToolTip(_("A message for ChatGPT / Claude that explains Onion Board's links and "
                        "lists your sounds, so it can set up your tools with you"))
        ai.clicked.connect(lambda: copy_prompt(mw, False, ai, self.state.setText))
        actions(f, *more, ai)
        aligned(f, self.state)
        f.add_button(_("Done")).clicked.connect(self.accept)
        self.refresh()

    def refresh(self):
        cfg = self.mw.cfg
        on = cfg.api_enabled and self.mw.remote.running
        self.btn_on.setVisible(not on)
        for b in self.link_btns:
            b.setEnabled(on)
        self.sound.setEnabled(on and self.sound.count() > 0)
        if not self.sound.count():
            self.btn_play.setEnabled(False)
        if not cfg.api_enabled:
            self.state.setText(_("Remote control is off: turn it on to get your links."))
        elif not on:
            self.state.setText(_("Remote control couldn't start: {error}. Try another port in "
                                 "Settings → Remote.", error=self.mw.remote.error))
        else:
            self.state.setText(_("On, at {host}:{port}. Pick a link to copy.",
                                 host=remote.HOST, port=self.mw.remote.port))

    def turn_on(self):
        self.mw.cfg.api_enabled = True
        self.mw._save_now()
        self.mw.remctl.apply_remote()
        self.refresh()

    def _copy(self, btn, action: str, query: str):
        def done():
            busy.flash(btn, _("✓  Copied"))
            busy.toast(self, html.escape(_("Copied. It holds your key: paste it only into your "
                                           "own tools, never into chat.")), "ok")
        copying.copy_text(link(self.mw.cfg, action, query), self, done, btn=btn)
