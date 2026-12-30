"""The Twitch card's help (Settings → Remote): a step-by-step guide to what *Connect
Twitch* does, and a ready-made message for an AI assistant (ChatGPT, Claude, …) that
knows the card, the person's rewards, alerts, chat rules and sounds, so it can walk
them through Twitch's side, the card and the few extras only the control API sets (a
voice for an alert, the reply texts…)."""
from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QPushButton, QWidget

from soundboard.control.api import remote, streamapi
from soundboard.i18n import _
from soundboard.ui.kit import busy, copying
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.features.setup.wizard.wizardkit import (
    GUIDE_W, actions, framed, rich, scrolled_steps,
)

PROMPT_SOUNDS = 120     # a big library: list this many names, the AI can ask for the rest


def _what_it_does(rule: dict) -> str:
    bits = []
    if rule.get("sound"):
        bits.append(f'the sound "{rule["sound"]}"')
    elif rule.get("category") == "*":
        bits.append("a random sound")
    elif rule.get("category"):
        bits.append(f'a random sound from the "{rule["category"]}" category')
    if rule.get("say"):
        bits.append(f'says "{rule["say"]}"')
    if rule.get("voice"):
        bits.append(f'puts on the "{rule["voice"]}" voice')
    return ", ".join(bits) + (" (switched off)" if rule.get("on", True) is False else "")


def _all_it_does(mw, kind: str, reward: str = "") -> str:
    """Every rule of an alert (or reward), from the smallest amount up."""
    want = " ".join(reward.split()).casefold()
    out = []
    for rule in streamapi.alert_rules(mw).get(kind, []):
        if streamapi.reward_of(rule) == want:
            low = float(rule.get("min") or 0)
            out.append((f"from {low:g}: " if low else "") + _what_it_does(rule))
    return "; ".join(out) or "nothing"


def twitch_prompt(mw) -> str:
    """A message to paste into ChatGPT / Claude / any AI assistant so it can help with
    the Twitch card: how it works, what's set now, and the control API calls for what
    the card itself has no switch for. The key is never in it."""
    from soundboard.features.settings.twitchrules import alert_names
    cfg, link = mw.cfg, mw.twitch
    base = f"http://{remote.HOST}:{cfg.api_port}"
    key = remote.KEY_PLACEHOLDER
    sounds = list(cfg.sounds)
    names = [f"- {m.name}" + (f"  (categories: {', '.join(m.tags)})" if m.tags else "")
             for m in sounds[:PROMPT_SOUNDS]]
    if len(sounds) > PROMPT_SOUNDS:
        names.append(f"- … and {len(sounds) - PROMPT_SOUNDS} more")
    if link is not None and link.connected:
        state = f"Connected, signed in as {cfg.twitch_login or '?'}."
        if link.refused:
            state += (" Twitch refuses to send these events to my channel: "
                      f"{', '.join(link.refused)}.")
        rewards_text = "\n".join(
            f'- "{t}": {_all_it_does(mw, "redeem", t)}' for t in link.rewards
        ) or "- (none: I have no channel point rewards yet)"
    else:
        state = "Not connected yet."
        rewards_text = "- (not connected, so not loaded yet)"
    alerts = "\n".join(f"- {kind}: {_all_it_does(mw, kind)}"
                       for kind, _name in alert_names())
    rules = streamapi.chat_rules(mw)
    shown = {**rules, "on": "on" if rules["on"] else "off",
             "category": rules["category"] or "(any)",
             "blocked": ", ".join(rules["blocked"]) or "(none)"}
    chat = "\n".join(f"- {k}: {shown[k]}" for k in (
        "on", "prefix", *streamapi.COMMANDS, "tts", "user_cooldown", "cooldown",
        "category", "blocked"))
    api_state = "on" if cfg.api_enabled else "off"
    return f"""\
I use Onion Board, a free Windows soundboard and voice changer, and I want help with \
its Twitch card (Settings → Remote → Twitch). Ask me what I want my stream to do \
(channel point rewards, alerts for follows / subs / bits / raids, chat commands), then \
give me beginner-friendly, click-by-click steps on Twitch's side and in Onion Board. \
If I'm not sure, suggest a few fun ideas using my own sounds below. Answer in the \
language I write to you in.

HOW THE TWITCH CARD WORKS
- "Connect Twitch" signs in with Twitch's device code: a Twitch page opens, I say yes \
(and type the code if it asks). No bot, no Streamer.bot, nothing else to install. \
Onion Board must be open while I stream (minimised to the tray is fine).
- Channel points: once connected, the card lists my channel point rewards and I pick \
what each one plays: nothing, a random sound (from any or one category), or one of my \
sounds. Only Twitch \
Affiliates and Partners have channel points. Rewards are made on Twitch (Creator \
Dashboard → Viewer Rewards → Channel Points → Manage Rewards), then "Reload rewards" \
on the card.
- Alerts: the same choices for Follow, Sub, Resub, Gift sub, Cheer (bits), Raid and Hype \
train. If Hype train shows a "Reconnect" button, I click it and say yes on Twitch once.
- Beside every reward and alert: a play button tests it (no viewer needed), and the \
sliders button ("More options") adds a line said in the computer voice. In that line \
{{user}}, {{amount}}, {{message}}, {{reward}}, {{months}} and {{count}} are filled in; the \
dialog lists the ones that alert has.
- Bigger cheers: the + beside Cheer (bits) adds one that starts at an amount I choose \
(say, from 100 bits); the highest one reached is the one that plays.
- Chat commands (one tick box): viewers type !sound <name>, !random [category] and \
!sounds (lists them); mods can !stop and !voice <name>; !say <text> is off by default. \
Onion Board posts its answers in my chat itself.
- "Chat rules" beside it: who may use each command (everyone, subs, VIPs, mods, only me, \
nobody), read chat aloud, how long each viewer and everyone waits between commands, the \
category chat can play, and blocked words.
- So my stream hears the sounds: Setup → Speakers and headphones → "Also play on", add a \
device set to "Clean, for streaming", then add that device in OBS as an Audio Output Capture.
- "Disconnect" makes Twitch forget the sign-in.

A FEW EXTRAS THE CARD HAS NO SWITCH FOR (Onion Board's local control API)
Only for these; everything above is done on the card. They need "Enable remote control" in \
Settings → Remote (now: {api_state}) and my key (Settings → Remote, click Show). The key \
isn't in this message: write {key} where it goes and remind me to replace it. I open each \
link once in my browser on this PC. The API only listens on this PC: never suggest \
port-forwarding it.
- A voice changer voice for an alert or reward: \
{base}/api/alerts?type=follow&voice=NAME&voice_seconds=30&token={key} (type follow, sub, \
resub, gift_sub, cheer, raid, hype_train, or redeem with reward=TITLE)
- Chat: {base}/api/chat_rules?token={key} with prefix=, voice_seconds= (how long !voice \
lasts), max_length= (characters read out), links=1 (read links out), reply_list=, \
reply_missing=.
- Names must match exactly (any case) and be URL-encoded (a space is %20).

MY SETUP RIGHT NOW
- Twitch: {state}
- Channel point rewards:
{rewards_text}
- Alerts:
{alerts}
- Chat rules:
{chat}
- Categories: {", ".join(cfg.categories) or "(none yet)"}
- Sounds ({len(sounds)}):
{chr(10).join(names) or "- (none yet)"}

If I let viewers make it speak their own text (!say, a "say something" reward, \
tts=), remind me that whatever they type is spoken on my stream: keep it to mods or \
subs, or a channel point reward, with a cooldown and blocked words.
"""


def copy_twitch_prompt(mw, owner: QWidget, btn: QPushButton) -> None:
    """The AI prompt onto the clipboard, and what to do with it."""
    def done():
        busy.flash(btn, _("✓ Copied"))
        busy.toast(owner, html.escape(_("Copied. Paste it into ChatGPT, Claude or any AI chat "
                                        "and say what you want your stream to do.")), "ok")
    copying.copy_text(twitch_prompt(mw), owner, done, btn=btn)


class TwitchGuide(QDialog):
    """The Twitch card in plain words, step by step, with the AI prompt at the bottom."""

    def __init__(self, parent, mw):
        super().__init__(parent)
        fit.watch(self)
        self.mw = mw
        self.setWindowTitle(_("Twitch guide"))
        self.setFixedWidth(GUIDE_W)
        f = framed(self, _("Twitch guide"))
        rich(f, _(
            "Your viewers can play your sounds: with <b>channel points</b>, with "
            "<b>alerts</b> when they follow, sub, cheer or raid, and with <b>!commands</b> "
            "in chat. Onion Board talks to Twitch itself, so there's no bot to set up."))

        rows, _col = scrolled_steps(f,
            _("<b>Connect.</b> Click <b>Connect Twitch</b>. A Twitch page opens: say yes "
              "to Onion Board (if it asks for a code, type the one the card shows). Keep "
              "Onion Board open while you stream (the tray is fine)."),
            _("<b>Channel points.</b> Make your rewards on Twitch first: Creator Dashboard "
              "→ Viewer Rewards → Channel Points. Then click <b>Reload rewards</b> on the "
              "card and pick a sound for each one, or <b>A random sound</b>. Channel points "
              "are only for Twitch affiliates and partners."),
            _("<b>Alerts.</b> Pick a sound for a follow, a sub, a gift sub, a cheer (bits), a "
              "raid and more, or leave it on <b>Nothing</b>. The <b>+</b> beside Cheer adds "
              "another sound for bigger cheers."),
            _("<b>Make it yours.</b> The buttons beside each one: <b>Test</b> plays it now, "
              "<b>More options</b> adds a line read out loud, like “Thanks {user}!”.",
              user="{user}"),
            _("<b>Chat commands.</b> Tick <b>Chat commands</b>. Viewers type <b>!sound</b> "
              "and a sound's name, <b>!random</b>, or <b>!sounds</b> for the list, and "
              "Onion Board answers in your chat. Mods can type <b>!stop</b>. <b>Chat rules</b> "
              "sets who may use each command, how long they wait, and blocked words."),
            _("<b>Try it.</b> Type <b>!random</b> in your own chat: you hear a sound."),
            _("<b>Let your stream hear the sounds.</b> Setup → Speakers and headphones → "
              "<b>Also play on</b>: add a device set to <b>Clean, for streaming</b>, then add "
              "that device in OBS: Sources → + → <i>Audio Output Capture</i>."),
            _("<b>Want ideas?</b> Click <b>Copy AI prompt</b> and paste it into ChatGPT or "
              "Claude. It knows your rewards and sounds and walks you through it."))
        for r in rows:
            r.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.btn_ai = QPushButton(_("Copy AI prompt"))
        icons.set_icon(self.btn_ai, "copy")
        self.btn_ai.setToolTip(_("A message for ChatGPT / Claude that explains the Twitch card "
                                 "and lists your rewards and sounds, so it can help you set "
                                 "it up"))
        self.btn_ai.clicked.connect(self._copy)
        actions(f, self.btn_ai)
        f.add_button(_("Done"), primary=True).clicked.connect(self.accept)

    def _copy(self):
        copy_twitch_prompt(self.mw, self, self.btn_ai)
