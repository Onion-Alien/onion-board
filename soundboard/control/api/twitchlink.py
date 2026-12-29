"""The live link to Twitch behind Settings → Remote's *Connect Twitch*: signing in (the
device code), then Twitch's EventSub socket, whose events go where a bot's would
(soundboard.control.api.streamapi): channel points, cheers, follows, subs and raids to the
alerts, chat lines to the chat commands, whose replies are posted back in chat.

MainWindow makes one ``TwitchLink`` (``MainWindow.twitch``). It lives on the UI thread;
Twitch's HTTP calls (soundboard.online.services.twitch) run on its own thread and come back here
through ``_answer``. Nothing runs unless the streamer connected, Twitch is offered
(twitch.CLIENT_ID) and its switch in Settings > Privacy & security is on.
"""
from __future__ import annotations

import collections
import html
import json
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QAbstractSocket

from soundboard.control.api import streamapi
from soundboard.core.reports import usage
from soundboard.core.runtime.pollthread import PollThread
from soundboard.i18n import _
from soundboard.online.network import net
from soundboard.online.services import twitch
from soundboard.sounds import library
from soundboard.ui.kit import busy
from soundboard.win import traycalls

# what Disconnect forgets, in config.json and its older copies
TWITCH_FIELDS = ("twitch_token", "twitch_refresh", "twitch_login", "twitch_user_id",
                 "twitch_share")

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

OFF, CONNECTING, ON, PROBLEM = "off", "connecting", "on", "problem"
RETRY_S = (5, 15, 30, 60, 120)   # waits before connecting again after the socket drops
KEEPALIVE_GRACE_S = 10           # on top of Twitch's keepalive before it counts as gone
SEEN_MAX = 500                   # message ids remembered (Twitch may send one twice)
VALIDATE_MS = 3600 * 1000        # Twitch wants a token that's kept in use checked hourly
GONE = ("authorization_revoked", "user_removed")   # revocations that end the sign-in


def _d(v) -> dict:
    return v if isinstance(v, dict) else {}


def _remember(ids: collections.OrderedDict, mid: str) -> None:
    ids[mid] = True
    while len(ids) > SEEN_MAX:
        ids.popitem(last=False)


class TwitchLink(QObject):
    changed = Signal()                  # state / message / the rewards changed
    code_ready = Signal(str, str)       # signing in: (the code, where to type it)
    login_done = Signal(bool, str)      # signed in (or not, and why)
    rewards_loaded = Signal(str)        # refresh_rewards() is done ("", or what went wrong)
    _answer = Signal(object, object)    # (then, result) from the worker thread
    _refreshed = Signal(object)         # new Tokens, from the worker thread

    def __init__(self, mw: MainWindow):
        super().__init__()
        self.mw = mw
        self.state = OFF
        self.message = ""
        self.rewards: list[str] = []
        self.refused: list[str] = []    # event types Twitch wouldn't send (no channel points…)
        self._worker = PollThread("twitch")
        self._answer.connect(self._on_answer)
        self._refreshed.connect(self._on_refreshed)
        self._sock = None               # the EventSub socket listened to
        self._next = None               # the one Twitch moved us to (session_reconnect)
        self._tries = 0
        self._seen: collections.OrderedDict = collections.OrderedDict()
        self.scopes: frozenset[str] | None = None   # what the sign-in allows (None: not known)
        self._signin = 0                # bumped by each sign-in: an older one's refresh is dropped
        self.reply_problem = ""         # why the last chat reply wasn't posted
        self._own: collections.OrderedDict = collections.OrderedDict()   # our replies' ids
        self._sending: list[str] = []   # replies on their way, their ids not known yet
        self._held: list[tuple[dict, dict | None]] = []   # the streamer's lines meanwhile
        self._login = None              # the device code being waited on
        self._login_until = 0.0
        self._gen = 0                   # bumped by stop(): answers for an older run are dropped
        # tokens a refresh got that aren't saved yet (set on the Twitch thread): Twitch's
        # refresh tokens work once, so a refresh whose answer was dropped (the link
        # restarted meanwhile) signed the streamer out on the next try
        self._rotated: twitch.Tokens | None = None
        self._retry = self._timer(self.apply)
        self._alive = self._timer(self._went_quiet)
        self._poll = self._timer(self._poll_login)
        self._hourly = self._timer(self._validate)
        self._hourly.setInterval(VALIDATE_MS)
        self._keepalive_s = 30.0
        net.on_change(self._net_changed)

    # ------------------------------------------------------------------ helpers

    def _timer(self, fn) -> QTimer:
        t = QTimer(self)
        t.setSingleShot(True)
        t.timeout.connect(fn)
        return t

    @property
    def connected(self) -> bool:
        """Signed in (whether or not the socket is up right now)."""
        return bool(self.mw.cfg.twitch_token)

    @property
    def hype_trains(self) -> bool:
        """False: signed in before Onion Board asked for hype trains. Connecting again
        (login()) adds them; everything else goes on working."""
        return self.scopes is None or twitch.HYPE_TRAIN in self.scopes

    def _run(self, work: Callable[[], object], then: Callable[[object], None]) -> None:
        """work() on the Twitch thread, then(result) back here (an exception is the result)."""
        gen = self._gen

        def job():
            try:
                out = work()
            except Exception as e:  # noqa: BLE001 - handed back and shown, never raised there
                out = e
            self._answer.emit((gen, then), out)
        self._worker.run(job)

    def _on_answer(self, key, out):
        gen, then = key
        if gen != self._gen:   # stopped (disconnected, quit) since it was asked
            return
        then(out)

    def _signed_in_call(self, call: Callable[[str], object],
                        then: Callable[[object], None]) -> None:
        """call(token) on the Twitch thread, then(result) back here. A token that ran out
        is refreshed and the call made once more. A sign-in Twitch no longer takes is
        shown, and then() isn't called."""
        def back(out):
            if isinstance(out, twitch.SignedOut):
                self._signed_out()
            else:
                then(out)
        self._run(lambda: self._with_token(call), back)

    def _with_token(self, call: Callable[[str], object]):
        """(Twitch thread.) Its jobs run one at a time and each reads the tokens when it
        starts, so there's never a second refresh with one that was used already."""
        cfg, signin = self.mw.cfg, self._signin
        # the ones not saved yet first: _keep_tokens saves them before it clears this
        now = self._rotated or twitch.Tokens(cfg.twitch_token, cfg.twitch_refresh)
        if not now.access:
            raise twitch.TwitchError("not signed in")
        try:
            return call(now.access)
        except twitch.TwitchError as e:
            if e.status != 401:
                raise
            if not now.refresh:
                raise twitch.SignedOut(str(e), e.status) from None
        try:
            new = twitch.refresh(now.refresh)
        except twitch.TwitchError as e:
            if e.status in (400, 401):
                raise twitch.SignedOut(str(e), e.status) from None
            raise
        if signin == self._signin:   # (not if they connected again meanwhile)
            self._rotated = new
            self._refreshed.emit(new)
        return call(new.access)

    def _on_refreshed(self, tokens):
        if tokens is not self._rotated:   # signed in again since
            return
        if self.connected:   # kept even when the link restarted meanwhile: see _rotated
            self._keep_tokens(tokens)
        else:
            self._rotated = None

    def _set(self, state: str, message: str = ""):
        if (state, message) != (self.state, self.message):
            self.state, self.message = state, message
            self.changed.emit()

    def _save(self):
        self.mw._save_now()   # on the saver's thread, never the whole config here

    def _keep_tokens(self, tokens: twitch.Tokens):
        self.mw.cfg.twitch_token, self.mw.cfg.twitch_refresh = tokens.access, tokens.refresh
        self._rotated = None
        self._save()

    # ------------------------------------------------------------------ signing in

    def login(self):
        """Ask Twitch for a code; code_ready says what to type where, login_done the end."""
        if not twitch.offered():
            self.login_done.emit(False, _("Twitch sign-in isn't set up in this version."))
            return
        if not net.allowed(twitch.FEATURE):
            self.login_done.emit(False, net.off_message(twitch.FEATURE))
            return
        usage.used("twitch-login")
        self._run(twitch.start_login, self._got_code)

    def cancel_login(self):
        self._login = None
        self._poll.stop()

    def _got_code(self, out):
        if isinstance(out, Exception):
            self.login_done.emit(False, _("Couldn't reach Twitch: {error}", error=str(out)))
            return
        self._login = out
        self._login_until = time.monotonic() + out.expires_in
        self.code_ready.emit(out.user_code, out.url)
        self._poll.start(int(out.interval * 1000))

    def _poll_login(self):
        code = self._login
        if code is None:
            return
        if time.monotonic() > self._login_until:
            self._login = None
            self.login_done.emit(False, _("The code ran out. Try again."))
            return
        self._run(lambda: twitch.finish_login(code.device_code), self._polled)

    def _polled(self, out):
        code = self._login
        if code is None:   # cancelled meanwhile
            return
        if isinstance(out, Exception):
            self._login = None
            usage.used("twitch-login-failed")
            self.login_done.emit(False, _("Twitch said no: {error}", error=str(out)))
            return
        if out is None:   # not yet
            self._poll.start(int(code.interval * 1000))
            return
        self._login = None
        self._run(lambda: (out, twitch.validate(out.access)), self._signed_in)

    def _signed_in(self, out):
        if isinstance(out, Exception):
            usage.used("twitch-login-failed")
            self.login_done.emit(False, _("Couldn't reach Twitch: {error}", error=str(out)))
            return
        tokens, who = out
        self.stop()   # connected again: the socket of the sign-in before goes
        self._signin += 1
        cfg = self.mw.cfg
        cfg.twitch_token, cfg.twitch_refresh = tokens.access, tokens.refresh
        self._rotated = None
        cfg.twitch_login = str(who.get("login") or "")
        cfg.twitch_user_id = str(who.get("user_id") or "")
        self._save()
        self.login_done.emit(True, cfg.twitch_login)
        self.apply()

    def disconnect(self):
        """Forget the sign-in (and tell Twitch to forget the token)."""
        cfg = self.mw.cfg
        token = cfg.twitch_token
        self.stop()
        cfg.twitch_token = cfg.twitch_refresh = cfg.twitch_login = cfg.twitch_user_id = ""
        cfg.twitch_share = False
        self._rotated = None
        self.rewards, self.refused, self.reply_problem = [], [], ""
        self.scopes = None
        self._signin += 1
        # once config.json is written without them (a save rotates the one before into
        # config.json.1): the older copies too, off the UI thread
        self.mw._save_now(lambda _ok: self._worker.run(
            lambda: library.scrub_old_configs(TWITCH_FIELDS)))
        if token and net.allowed(twitch.FEATURE):
            self._worker.run(lambda: twitch.revoke(token))
        self._set(OFF)

    # ------------------------------------------------------------------ the socket

    def apply(self):
        """Connect, or stay away, to match the sign-in and the switches."""
        if not self.connected or not twitch.offered():
            self.stop()
            self._set(OFF)
            return
        if not net.allowed(twitch.FEATURE):
            self.stop()
            self._set(PROBLEM, net.off_message(twitch.FEATURE))
            return
        if self._sock is not None:
            return
        self._set(CONNECTING)
        self._signed_in_call(twitch.validate, self._token_ok)

    def _signed_out(self):
        """Twitch ended the sign-in: only connecting again helps."""
        self.stop()
        cfg = self.mw.cfg
        cfg.twitch_token = cfg.twitch_refresh = ""
        self._rotated = None
        # as Disconnect: signing in again (maybe as another account) asks again
        cfg.twitch_share = False
        self._save()
        self._set(PROBLEM, _("Twitch signed you out. Connect again."))
        # mid-stream, with Settings shut, nothing else would say why it went quiet
        tray = getattr(self.mw, "tray", None)
        if self.mw.isVisible() or tray is None:
            busy.toast(self.mw, html.escape(self.message), "warn")
        else:
            traycalls.say(tray, "Onion Board", self.message)

    def _token_ok(self, out):
        if isinstance(out, twitch.TwitchError) and out.status in (400, 401):
            self._signed_out()
            return
        if isinstance(out, Exception):
            self._later(_("Couldn't reach Twitch: {error}", error=str(out)))
            return
        given = _d(out).get("scopes")
        scopes = frozenset(map(str, given)) if isinstance(given, list) else None
        if scopes != self.scopes:
            self.scopes = scopes
            self.changed.emit()
        self._hourly.start()
        self._fetch_rewards()
        self._open(twitch.EVENTSUB_WS)

    def _validate(self):
        """The hourly check. Twitch not answering isn't a no: the next one asks again."""
        self._signed_in_call(twitch.validate, lambda _out: self._hourly.start())

    def _fetch_rewards(self, done: Callable[[str], None] | None = None):
        uid = self.mw.cfg.twitch_user_id

        def got(out):
            if isinstance(out, list) and out != self.rewards:
                self.rewards = out
                self.changed.emit()
            if isinstance(out, Exception):
                log.info("couldn't load the channel point rewards: %s", out)
            if done is not None:
                done(_("Couldn't reach Twitch: {error}", error=str(out))
                     if isinstance(out, Exception) else "")
        self._signed_in_call(lambda token: twitch.rewards(token, uid), got)

    def refresh_rewards(self):
        """Ask Twitch for the rewards again; rewards_loaded says how it went."""
        if self.state == ON:
            self._fetch_rewards(self.rewards_loaded.emit)
        else:
            self.rewards_loaded.emit(self.message or _("Connecting"))

    def _open(self, url: str, moving: bool = False, roots: bool = False):
        """`roots`: check its certificate with the public roots too (net.qt_public_roots)."""
        from PySide6.QtWebSockets import QWebSocket
        sock = QWebSocket()
        if roots:
            sock.setSslConfiguration(net.qt_public_roots())
        sock.setProxy(net.qt_proxy(twitch.FEATURE))   # the relay: the switches, proxy, Tor
        sock.textMessageReceived.connect(lambda text, s=sock: self._message(s, text))
        sock.disconnected.connect(lambda s=sock: self._closed(s, roots))
        if moving:
            self._next = sock
        else:
            self._sock = sock
        sock.open(QUrl(url))

    def _drop(self, sock):
        if sock is None:
            return
        try:
            sock.disconnected.disconnect()
        except (RuntimeError, TypeError):
            pass
        # Already closed: only freed. Closing it again from its own `disconnected`, after a
        # refused certificate, crashed Qt (an access violation)
        if sock.state() != QAbstractSocket.SocketState.UnconnectedState:
            sock.close()
        sock.deleteLater()

    def stop(self):
        self._gen += 1
        self._retry.stop()
        self._alive.stop()
        self._hourly.stop()
        self.cancel_login()
        # the answers that would have cleared these are dropped (_gen)
        self._sending, self._held = [], []
        for s in (self._sock, self._next):
            self._drop(s)
        self._sock = self._next = None

    def quit(self):
        self.stop()
        self._worker.stop()

    def _later(self, why: str):
        """The socket's gone: try again after a wait that grows."""
        for s in (self._sock, self._next):
            self._drop(s)
        self._sock = self._next = None
        self._alive.stop()
        wait = RETRY_S[min(self._tries, len(RETRY_S) - 1)]
        self._tries += 1
        self._set(PROBLEM, why or _("Lost the connection to Twitch. Trying again…"))
        self._retry.start(wait * 1000)

    def _closed(self, sock, roots: bool = False):
        if sock is not self._sock and sock is not self._next:
            return
        if (not roots and sock.error() == QAbstractSocket.SocketError.SslHandshakeFailedError
                and net.qt_try_roots(twitch.FEATURE, sock.requestUrl())):
            log.info("Twitch's certificate was refused (%s); checking it with the public "
                     "roots", sock.errorString())
            self._drop(sock)
            self._open(sock.requestUrl().toString(), sock is self._next, roots=True)
            return
        self._later(_("Lost the connection to Twitch. Trying again…"))

    def _went_quiet(self):
        self._later(_("Twitch went quiet. Connecting again…"))

    def _net_changed(self):
        # a switch, Offline mode or the proxy changed: start again the new way
        if self.connected:
            self.stop()
            self.apply()

    # ------------------------------------------------------------------ Twitch's messages

    def _message(self, sock, text: str):
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        meta = _d(msg.get("metadata"))
        payload = _d(msg.get("payload"))
        kind = meta.get("message_type")
        session = _d(payload.get("session"))
        if kind == "session_welcome":
            self._keepalive(session.get("keepalive_timeout_seconds"))
            if sock is self._next:   # moved by Twitch: the subscriptions come along
                self._drop(self._sock)
                self._sock, self._next = sock, None
                return
            self._subscribe(str(session.get("id") or ""))
        elif kind == "session_keepalive":
            self._keepalive()
        elif kind == "session_reconnect":
            url = str(session.get("reconnect_url") or "")
            if url.startswith("wss://"):
                self._open(url, moving=True)
        elif kind == "notification":
            self._keepalive()
            mid = str(meta.get("message_id") or "")
            if mid:
                if mid in self._seen:
                    return
                _remember(self._seen, mid)
            self.handle(payload, meta)
        elif kind == "revocation":
            self._revoked(_d(payload.get("subscription")))

    def _revoked(self, sub: dict):
        """Twitch stopped sending something for good."""
        kind, why = str(sub.get("type") or ""), sub.get("status")
        log.info("Twitch stopped sending %s (%s)", kind, why)
        if why in GONE:
            # Onion Board was taken off the channel's connections (or the account is
            # gone): one comes for every event. Connecting again finds the token dead
            # and says so, or listens afresh if they've said yes again
            self.stop()
            self.apply()
            return
        if kind and kind not in self.refused:
            self.refused = [*self.refused, kind]
            self.changed.emit()

    def _keepalive(self, seconds=None):
        if seconds:
            self._keepalive_s = float(seconds)
        self._alive.start(int((self._keepalive_s + KEEPALIVE_GRACE_S) * 1000))

    def _subscribe(self, session_id: str):
        uid, scopes = self.mw.cfg.twitch_user_id, self.scopes

        def done(out):
            if isinstance(out, Exception):
                self._later(_("Couldn't reach Twitch: {error}", error=str(out)))
                return
            self.refused = out
            self._tries = 0
            self._set(ON)
        self._signed_in_call(lambda token: twitch.subscribe(token, uid, session_id, scopes),
                             done)

    def handle(self, payload: dict, meta: dict | None = None) -> tuple[int, object]:
        """One event from Twitch: a chat line to the chat commands (the reply posted back),
        anything else to the alerts. What streamapi answered."""
        mw = self.mw
        sub = _d(payload.get("subscription"))
        event = _d(payload.get("event"))
        chat = sub.get("type") == "channel.chat.message"
        usage.used("twitch-chat" if chat else "twitch-event")   # the kind only (usage.py)
        if chat:
            home = str(event.get("source_broadcaster_user_id") or "")
            if home and home != mw.cfg.twitch_user_id:
                # Shared Chat: a copy of a line from another channel's chat, with the
                # badges it has there. Only this channel's viewers run this board
                return 200, {"handled": False, "reason": "another channel's chat", "reply": ""}
            if self._is_own(payload, event, meta):
                return 200, {"handled": False, "reason": "Onion Board's own reply", "reply": ""}
            badges = {b.get("set_id") for b in event.get("badges") or [] if isinstance(b, dict)}
            message = _d(event.get("message"))
            params = {"user": str(event.get("chatter_user_name") or ""),
                      "message": str(message.get("text") or ""),
                      "mod": "1" if "moderator" in badges else "0",
                      "sub": "1" if badges & {"subscriber", "founder"} else "0",
                      "vip": "1" if "vip" in badges else "0",
                      "broadcaster": "1" if "broadcaster" in badges else "0"}
            status, body = streamapi.chat(mw, params)
            reply = body.get("reply") if isinstance(body, dict) else ""
            if reply:
                self._reply(str(reply))
            return status, body
        return streamapi.event(mw, {"_body": {"subscription": sub, "event": event,
                                               "metadata": meta or {}}})

    # ------------------------------------------------------------------ our own replies

    def _reply(self, text: str):
        uid = self.mw.cfg.twitch_user_id
        self._sending.append(text)
        self._signed_in_call(lambda token: twitch.send_chat(token, uid, text),
                             lambda out: self._sent(text, out))

    def _is_own(self, payload: dict, event: dict, meta: dict | None) -> bool:
        """A reply is posted as the streamer, so it comes back as a line of theirs: known
        by the id Twitch gave it. One that's here before that id is kept back until the
        id is known (True: not now); a command they type never waits."""
        if str(event.get("message_id") or "") in self._own:
            return True
        if not self._sending or str(event.get("chatter_user_id") or "") \
                != self.mw.cfg.twitch_user_id:
            return False
        text = " ".join(str(_d(event.get("message")).get("text") or "").split())
        ours = any(text == " ".join(s.split()) for s in self._sending)
        if text.startswith(str(streamapi.chat_rules(self.mw)["prefix"])) and not ours:
            return False
        self._held.append((payload, meta))
        return True

    def _sent(self, text: str, out):
        if text in self._sending:
            self._sending.remove(text)
        problem = ""
        if isinstance(out, Exception):
            log.info("couldn't post the reply in chat: %s", out)
            problem = str(out)
        elif out:
            _remember(self._own, str(out))
        if problem != self.reply_problem:
            self.reply_problem = problem
            self.changed.emit()
        if not self._sending:   # every id is known: the lines kept back meanwhile
            held, self._held = self._held, []
            for payload, meta in held:
                self.handle(payload, meta)
