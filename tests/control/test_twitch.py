"""Connect Twitch: the calls to Twitch (soundboard.online.services.twitch, with a stand-in for its
servers) and the live link (soundboard.control.api.twitchlink) turning its events into
alerts and chat commands."""
import io
import json
import types
import urllib.error

import numpy as np
import pytest
import uicheck

from conftest import process_events
from soundboard.control.api import streamapi, twitchlink
from soundboard.online.network import net
from soundboard.online.services import twitch
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)


class FakeTwitch:
    """Answers net.urlopen like Twitch would; `answers[(method, path)]` is (status, body)."""

    def __init__(self):
        self.calls = []
        self.answers = {}

    def __call__(self, req, timeout=30, feature=None, direct=False):
        assert feature == "twitch"
        path = req.full_url.split("?")[0].replace("https://id.twitch.tv", "").replace(
            "https://api.twitch.tv", "")
        body = req.data.decode() if req.data else ""
        self.calls.append((req.get_method(), path, body, dict(req.header_items())))
        status, out = self.answers.get((req.get_method(), path), (200, {}))
        raw = json.dumps(out).encode()
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "no", {}, io.BytesIO(raw))
        return io.BytesIO(raw)


@pytest.fixture
def fake(monkeypatch):
    f = FakeTwitch()
    monkeypatch.setattr(net, "urlopen", f)
    monkeypatch.setattr(twitch, "CLIENT_ID", "test-client")
    return f


def test_signing_in_asks_for_a_code_then_waits_for_the_yes(fake):
    fake.answers[("POST", "/oauth2/device")] = (200, {
        "device_code": "dev-1", "user_code": "ABCD-EFGH", "interval": 5, "expires_in": 1800,
        "verification_uri": "https://www.twitch.tv/activate?public=true&device-code=ABCD"})
    code = twitch.start_login()
    assert (code.user_code, code.device_code, code.interval) == ("ABCD-EFGH", "dev-1", 5.0)
    method, path, body, headers = fake.calls[-1]
    assert "client_id=test-client" in body and "channel%3Aread%3Aredemptions" in body
    fake.answers[("POST", "/oauth2/token")] = (400, {"status": 400,
                                                     "message": "authorization_pending"})
    assert twitch.finish_login("dev-1") is None
    fake.answers[("POST", "/oauth2/token")] = (400, {"status": 400, "message": "access_denied"})
    with pytest.raises(twitch.TwitchError):
        twitch.finish_login("dev-1")
    fake.answers[("POST", "/oauth2/token")] = (200, {"access_token": "a1", "refresh_token": "r1"})
    assert twitch.finish_login("dev-1") == twitch.Tokens("a1", "r1")


def test_helix_calls(fake):
    fake.answers[("GET", "/helix/channel_points/custom_rewards")] = (200, {"data": [
        {"title": "Hydrate"}, {"title": "honk"}, {"title": " "}, {"title": "Hydrate"}]})
    assert twitch.rewards("tok", "42") == ["honk", "Hydrate"]
    assert fake.calls[-1][3]["Authorization"] == "Bearer tok"
    assert fake.calls[-1][3]["Client-id"] == "test-client"
    fake.answers[("GET", "/helix/channel_points/custom_rewards")] = (403, {"message": "no"})
    assert twitch.rewards("tok", "42") == []           # no channel points yet
    # every event asked for on the socket; one refused doesn't stop the rest
    seen = []

    def sub(req, timeout=30, feature=None, direct=False):
        b = json.loads(req.data)
        seen.append(b)
        if b["type"].startswith("channel.channel_points"):
            raise urllib.error.HTTPError(req.full_url, 403, "no", {}, io.BytesIO(b"{}"))
        return io.BytesIO(b"{}")
    net.urlopen = sub
    refused = twitch.subscribe("tok", "42", "sess-1")
    assert refused == ["channel.channel_points_custom_reward_redemption.add"]
    assert len(seen) == len(twitch.SUBSCRIPTIONS)
    follow = next(b for b in seen if b["type"] == "channel.follow")
    assert follow["condition"] == {"broadcaster_user_id": "42", "moderator_user_id": "42"}
    assert follow["transport"] == {"method": "websocket", "session_id": "sess-1"}
    assert next(b for b in seen if b["type"] == "channel.raid")["condition"] == {
        "to_broadcaster_user_id": "42"}


def test_switched_off_means_nothing_is_sent(monkeypatch):
    monkeypatch.setattr(twitch, "CLIENT_ID", "test-client")
    net.configure_features(off=["twitch"])
    with pytest.raises(twitch.TwitchError):
        twitch.validate("tok")
    net.configure_features(offline=True)
    with pytest.raises(twitch.TwitchError):
        twitch.start_login()


# --------------------------------------------------------------------------- the live link

@pytest.fixture
def window(main_window, monkeypatch):  # noqa: F811
    w = main_window
    for sid in ("s0", "s1"):
        w.audio[sid] = np.zeros((480, 2), np.float32)
    w.played = []
    w.playctl.play = w.played.append
    monkeypatch.setattr(twitch, "CLIENT_ID", "test-client")
    return w


class Link:
    """The window's TwitchLink with Twitch's calls stood in for and no real socket."""

    def __init__(self, w, monkeypatch):
        self.w = w
        self.calls = []
        self.opened = []
        self.validate_status = 200
        self.dead = set()             # access tokens Twitch no longer takes (401)
        self.refresh_fails = None     # a TwitchError refresh() answers with
        self.scopes = twitch.SCOPES   # what the sign-in allows
        self.sent = "msg"             # send_chat's message id, or a TwitchError
        link = self.link = w.twitch
        for name in ("start_login", "finish_login", "validate", "refresh", "rewards",
                     "subscribe", "send_chat", "revoke"):
            monkeypatch.setattr(twitch, name, getattr(self, name))
        monkeypatch.setattr(link, "_open", lambda url, moving=False: self.opened.append(
            (url, moving)) or setattr(link, "_next" if moving else "_sock", object()))
        monkeypatch.setattr(link, "_drop",
                            lambda s: s is not None and self.calls.append(("drop", s)))

    def start_login(self):
        self.calls.append(("start_login",))
        return twitch.DeviceCode("dev", "WXYZ", "https://www.twitch.tv/activate", 0.01, 60)

    def finish_login(self, code):
        self.calls.append(("finish_login", code))
        n = sum(c[0] == "finish_login" for c in self.calls)
        return None if n < 2 else twitch.Tokens("tok", "ref")

    def _check(self, token):
        if token in self.dead:
            raise twitch.TwitchError("Invalid OAuth token", 401)

    def validate(self, token):
        self.calls.append(("validate", token))
        self._check(token)
        if self.validate_status == 401 and token == "tok":
            raise twitch.TwitchError("invalid", 401)
        return {"login": "streamer", "user_id": "42", "scopes": list(self.scopes)}

    def refresh(self, token):
        self.calls.append(("refresh", token))
        if self.refresh_fails:
            raise self.refresh_fails
        # each works once, as Twitch's do
        if sum(c == ("refresh", token) for c in self.calls) > 1:
            raise twitch.TwitchError("Invalid refresh token", 400)
        return twitch.Tokens("tok2", "ref2")

    def rewards(self, token, uid):
        self.calls.append(("rewards", token))
        self._check(token)
        return ["Honk", "Hydrate"]

    def subscribe(self, token, uid, sid, scopes=None):
        self.asked_scopes = scopes
        self.calls.append(("subscribe", token, uid, sid))
        return []

    def send_chat(self, token, uid, msg):
        self.calls.append(("send_chat", msg))
        self._check(token)
        if isinstance(self.sent, Exception):
            raise self.sent
        return self.sent

    def revoke(self, token):
        self.calls.append(("revoke", token))

    def message(self, mtype, payload, mid="", sock=None):
        self.link._message(sock or self.link._sock, json.dumps(
            {"metadata": {"message_type": mtype, "message_id": mid}, "payload": payload}))

    def welcome(self, sid="sess-1", sock=None):
        self.message("session_welcome", {"session": {"id": sid, "keepalive_timeout_seconds": 30}},
                     sock=sock)


def notification(kind, event):
    return {"subscription": {"type": kind}, "event": event}


def chat_line(text, user="Viewer", uid="7", badges=(), **more):
    return notification("channel.chat.message", {
        "broadcaster_user_id": "42", "chatter_user_id": uid, "chatter_user_name": user,
        "message": {"text": text}, "badges": [{"set_id": b} for b in badges], **more})


def connected(qapp, w, monkeypatch):
    """The link signed in and listening."""
    t = Link(w, monkeypatch)
    w.cfg.twitch_token, w.cfg.twitch_refresh, w.cfg.twitch_user_id = "tok", "ref", "42"
    w.cfg.twitch_login = "streamer"
    t.link.apply()
    assert process_events(qapp, lambda: t.opened)
    t.welcome()
    assert process_events(qapp, lambda: t.link.state == twitchlink.ON and t.link.rewards)
    return t


def asked(t, what):
    return [c for c in t.calls if c[0] == what]


def test_connect_signs_in_then_listens(qapp, window, monkeypatch):
    w = window
    t = Link(w, monkeypatch)
    codes, done = [], []
    t.link.code_ready.connect(lambda c, u: codes.append((c, u)))
    t.link.login_done.connect(lambda ok, m: done.append((ok, m)))
    t.link.login()
    assert process_events(qapp, lambda: done)
    assert codes == [("WXYZ", "https://www.twitch.tv/activate")] and done == [(True, "streamer")]
    cfg = w.cfg
    assert (cfg.twitch_token, cfg.twitch_refresh, cfg.twitch_login, cfg.twitch_user_id) == (
        "tok", "ref", "streamer", "42")
    assert process_events(qapp, lambda: t.opened)
    assert t.opened == [(twitch.EVENTSUB_WS, False)] and t.link.state == twitchlink.CONNECTING
    t.welcome()
    assert process_events(qapp, lambda: t.link.state == twitchlink.ON)
    assert ("subscribe", "tok", "42", "sess-1") in t.calls
    assert process_events(qapp, lambda: t.link.rewards == ["Honk", "Hydrate"])
    # the tokens never go into a backup
    from soundboard.core.userdata import backup
    assert {"twitch_token", "twitch_refresh"} <= backup.LOCAL_SETTINGS


def test_events_play_what_the_alerts_say(qapp, window, monkeypatch):
    w = window
    t = Link(w, monkeypatch)
    w.cfg.twitch_token, w.cfg.twitch_user_id = "tok", "42"
    streamapi.set_alerts(w, {"type": "redeem", "reward": "Honk", "sound": "Airhorn"})
    streamapi.set_alerts(w, {"type": "follow", "sound": "Boom"})
    t.link.apply()
    assert process_events(qapp, lambda: t.opened)
    t.welcome()
    redeem = notification("channel.channel_points_custom_reward_redemption.add",
                          {"id": "r1", "user_name": "Ann", "reward": {"title": "Honk"}})
    t.message("notification", redeem, mid="m1")
    assert w.played == ["s1"]
    t.message("notification", redeem, mid="m1")           # Twitch sent it twice
    assert w.played == ["s1"]
    t.message("notification", notification("channel.follow", {"user_name": "Bo"}), mid="m2")
    assert w.played == ["s1", "s0"]


def test_chat_commands_and_their_replies(qapp, window, monkeypatch):
    w = window
    t = Link(w, monkeypatch)
    w.cfg.twitch_token, w.cfg.twitch_user_id = "tok", "42"

    def line(text, mid, badges=()):
        return notification("channel.chat.message", {
            "chatter_user_name": "Viewer", "message": {"text": text},
            "badges": [{"set_id": b} for b in badges]}), mid
    status, body = t.link.handle(*line("!sound airhorn", "c1"))
    assert body["handled"] and w.played == ["s1"]
    status, body = t.link.handle(*line("!sounds", "c2", badges=("moderator",)))
    assert body["reply"]
    assert process_events(qapp, lambda: any(c[0] == "send_chat" for c in t.calls))
    assert ("send_chat", body["reply"]) in t.calls
    # a mod badge counts as a mod: !stop is for mods
    status, body = t.link.handle(*line("!stop", "c3"))
    assert not body["handled"]
    status, body = t.link.handle(*line("!stop", "c4", badges=("moderator",)))
    assert body["handled"]


def test_an_old_token_is_refreshed_and_kept(qapp, window, monkeypatch):
    w = window
    t = Link(w, monkeypatch)
    t.validate_status = 401
    w.cfg.twitch_token, w.cfg.twitch_refresh, w.cfg.twitch_user_id = "tok", "ref", "42"
    t.link.apply()
    assert process_events(qapp, lambda: t.opened)
    assert ("refresh", "ref") in t.calls
    assert (w.cfg.twitch_token, w.cfg.twitch_refresh) == ("tok2", "ref2")


def test_signed_out_by_twitch_the_channel_name_opt_in_is_asked_again(qapp, window,
                                                                     monkeypatch):
    """Twitch ended the sign-in: whoever connects next (maybe another account) is asked
    again before its channel's name is sent, as after Disconnect."""
    w = window
    t = Link(w, monkeypatch)
    w.cfg.twitch_token, w.cfg.twitch_refresh, w.cfg.twitch_share = "tok", "ref", True
    t.link._token_ok(twitch.TwitchError("invalid refresh token", 400))
    assert w.cfg.twitch_token == "" and w.cfg.twitch_share is False
    assert t.link.state == twitchlink.PROBLEM


def test_switched_off_or_disconnected_it_stays_away(qapp, window, monkeypatch):
    w = window
    t = Link(w, monkeypatch)
    w.cfg.twitch_token, w.cfg.twitch_user_id, w.cfg.twitch_share = "tok", "42", True
    net.configure_features(off=["twitch"])
    t.link.apply()
    assert t.link.state == twitchlink.PROBLEM and "Privacy" in t.link.message
    process_events(qapp, lambda: False, timeout=0.2)
    assert not t.opened and not t.calls
    net.configure_features()          # back on: it connects by itself
    assert process_events(qapp, lambda: t.opened)
    t.link.disconnect()
    assert w.cfg.twitch_token == "" and w.cfg.twitch_login == ""
    assert w.cfg.twitch_share is False   # a new account is asked again
    assert t.link.state == twitchlink.OFF
    assert process_events(qapp, lambda: ("revoke", "tok") in t.calls)


def test_the_socket_moving_and_going_quiet(qapp, window, monkeypatch):
    w = window
    t = Link(w, monkeypatch)
    w.cfg.twitch_token, w.cfg.twitch_user_id = "tok", "42"
    t.link.apply()
    assert process_events(qapp, lambda: t.opened)
    t.welcome()
    assert process_events(qapp, lambda: t.link.state == twitchlink.ON)
    old = t.link._sock
    t.message("session_reconnect", {"session": {"reconnect_url": "wss://eventsub.example/ws?x"}})
    assert t.opened[-1] == ("wss://eventsub.example/ws?x", True)
    new = t.link._next
    t.welcome("sess-2", sock=new)
    assert t.link._sock is new and ("drop", old) in t.calls
    assert sum(c[0] == "subscribe" for c in t.calls) == 1   # the subscriptions moved with it
    t.message("session_reconnect", {"session": {"reconnect_url": "http://evil.example/"}})
    assert len(t.opened) == 2                                # only Twitch's wss:// moves it
    t.link._went_quiet()
    assert t.link.state == twitchlink.PROBLEM and t.link._retry.isActive()


def test_the_settings_card(qapp, window, monkeypatch):
    from soundboard.ui.kit import busy
    from soundboard.features.settings import twitchcard, twitchrules
    w = window
    monkeypatch.setattr(busy, "toast", lambda *a, **k: None)
    monkeypatch.setattr(w.twitch, "apply", lambda: None)
    w.cfg.twitch_token, w.cfg.twitch_login, w.cfg.twitch_user_id = "tok", "streamer", "42"
    w.twitch.rewards = ["Honk", "Hydrate"]
    w.twitch.state = twitchlink.ON
    w.setctl.open_settings("remote")
    process_events(qapp, lambda: w.setctl._settings_dlg is not None)
    card = w.setctl._settings_dlg.findChildren(twitchcard.TwitchCard)[0]
    assert card.pill.text() == "Connected" and card.on.isVisibleTo(card.card)
    box = card.reward_pickers["Honk"]
    box.setCurrentIndex(box.findData("Airhorn"))
    box.activated.emit(box.currentIndex())
    assert twitchrules.rule_for(w, "redeem", "honk")["sound"] == "Airhorn"
    raid = card.alert_pickers["raid"]
    raid.setCurrentIndex(raid.findData(twitchrules.RANDOM))
    raid.activated.emit(raid.currentIndex())
    assert twitchrules.rule_for(w, "raid")["category"] == "*"
    raid.setCurrentIndex(0)   # Nothing
    raid.activated.emit(0)
    assert twitchrules.rule_for(w, "raid") is None
    # a reward gone from Twitch: its row goes too, at once
    old = card.reward_pickers["Hydrate"]
    w.twitch.rewards = ["Honk"]
    w.twitch.changed.emit()
    assert list(card.reward_pickers) == ["Honk"] and old.parent() is None
    assert card.reward_pickers["Honk"].currentData() == "Airhorn"
    # a reward's title is the streamer's own text: shown as it is, never as markup
    from PySide6.QtCore import Qt
    w.twitch.rewards = ["<b>Bold</b> <img src=x>"]
    w.twitch.changed.emit()
    label = card.rewards_box.itemAtPosition(0, 0).widget()
    assert label.text() == "<b>Bold</b> <img src=x>"
    assert label.textFormat() == Qt.TextFormat.PlainText
    # set some other way (/api/alerts with a line to say): shown, and a sound picked on
    # top keeps the line; Nothing takes only the sound away
    streamapi.set_alerts(w, {"type": "follow", "say": "Thanks {user}"})
    w.twitch.changed.emit()
    follow = card.alert_pickers["follow"]
    key = ("follow", "", 0.0)
    assert follow.currentText() == "No sound"
    assert card.alert_rows.words[key].text() == "Says “Thanks {user}”"
    follow.setCurrentIndex(follow.findData("Boom"))
    follow.activated.emit(follow.currentIndex())
    rule = twitchrules.rule_for(w, "follow")
    assert (rule["say"], rule["sound"]) == ("Thanks {user}", "Boom")
    follow.setCurrentIndex(0)
    follow.activated.emit(0)
    assert twitchrules.rule_for(w, "follow")["say"] == "Thanks {user}"
    card.chat.setChecked(False)
    assert streamapi.chat_rules(w)["on"] is False
    # the name for the developer: on the connected card only, off until ticked
    assert card.share.isVisibleTo(card.card) and not card.share.isChecked()
    assert not w.cfg.twitch_share
    card.share.setChecked(True)
    assert w.cfg.twitch_share is True
    disconnected = []
    monkeypatch.setattr(w.twitch, "disconnect", lambda: disconnected.append(1))
    card.btn_disconnect.click()
    assert disconnected


def test_no_card_without_a_client_id(qapp, window, monkeypatch):
    from soundboard.features.settings import twitchcard
    monkeypatch.setattr(twitch, "CLIENT_ID", "")
    window.setctl.open_settings("remote")
    process_events(qapp, lambda: window.setctl._settings_dlg is not None)
    assert not window.setctl._settings_dlg.findChildren(twitchcard.TwitchCard)


def test_the_cards_guide_and_ai_prompt(qapp, window, monkeypatch):
    from PySide6.QtWidgets import QApplication, QPushButton
    from soundboard.ui.kit import busy
    from soundboard.features.settings import twitchcard, twitchguide, twitchrules
    w = window
    monkeypatch.setattr(busy, "toast", lambda *a, **k: None)
    monkeypatch.setattr(w.twitch, "apply", lambda: None)
    w.cfg.twitch_token, w.cfg.twitch_login, w.cfg.twitch_user_id = "tok", "streamer", "42"
    w.twitch.rewards = ["Honk", "Hydrate"]
    w.twitch.state = twitchlink.ON
    w.cfg.api_token = "secret-key-123"
    twitchrules.set_rule(w, "redeem", "Airhorn", "Honk")
    twitchrules.set_rule(w, "raid", twitchrules.RANDOM)
    # what's set now goes in, the secrets never do
    p = twitchguide.twitch_prompt(w)
    assert "signed in as streamer" in p
    assert '"Honk": the sound "Airhorn"' in p and '"Hydrate": nothing' in p
    assert "- raid: a random sound" in p and "- Airhorn" in p
    assert "YOUR-KEY" in p and "secret-key-123" not in p and "tok" not in p.split()
    # both buttons on the card: the AI prompt is copied, the guide opens
    w.setctl.open_settings("remote")
    process_events(qapp, lambda: w.setctl._settings_dlg is not None)
    card = w.setctl._settings_dlg.findChildren(twitchcard.TwitchCard)[0]
    shown = [b for b in card.on.findChildren(QPushButton) if b.isVisibleTo(card.card)]
    ai = next(b for b in shown if b.text() == "Copy AI prompt")
    ai.click()
    assert QApplication.clipboard().text() == p
    opened = []
    monkeypatch.setattr(twitchguide.TwitchGuide, "exec", lambda self: opened.append(self) or 0)
    next(b for b in shown if b.text() == "Twitch guide").click()
    assert len(opened) == 1


def test_a_refresh_answered_after_a_restart_of_the_link_is_kept(qapp, window, monkeypatch):
    """Twitch's refresh tokens work once: a refresh whose answer came back after the
    link restarted (a switch, Offline mode) was dropped, and the next try with the old
    refresh token signed the streamer out."""
    w = window
    t = Link(w, monkeypatch)
    t.validate_status = 401
    w.cfg.twitch_token, w.cfg.twitch_refresh, w.cfg.twitch_user_id = "tok", "ref", "42"
    t.link.apply()
    t.link.stop()     # restarted before the answer came back
    assert process_events(qapp, lambda: w.cfg.twitch_token == "tok2")
    assert w.cfg.twitch_refresh == "ref2"
    t.link.apply()
    assert process_events(qapp, lambda: t.opened)
    assert [c for c in t.calls if c[0] == "refresh"] == [("refresh", "ref")]


def test_disconnect_clears_the_older_copies_of_the_settings(qapp, window, monkeypatch):
    import json

    from soundboard.sounds import library
    w = window
    Link(w, monkeypatch)
    old = library.CONFIG_PATH.with_name("config.json.1")
    old.write_text(json.dumps({"twitch_token": "tok", "twitch_refresh": "ref",
                               "theme": "Neon"}), "utf-8")
    w.cfg.twitch_token = "tok"
    w.twitch.disconnect()

    def cleared():   # (the save may have rotated it on to config.json.2)
        for f in library.CONFIG_PATH.parent.glob("config.json*"):
            try:
                raw = json.loads(f.read_text("utf-8"))
            except (OSError, ValueError):   # being written
                return False
            if raw.get("twitch_token") or raw.get("twitch_refresh"):
                return False
        return True
    assert process_events(qapp, cleared)
    assert any("Neon" in f.read_text("utf-8")
               for f in library.CONFIG_PATH.parent.glob("config.json.*"))   # the rest kept


# --------------------------------------------------------------------------- while it's on

def test_a_token_that_runs_out_mid_stream_is_refreshed_and_the_reply_still_goes(
        qapp, window, monkeypatch):
    """Twitch's tokens last about 4 hours: from then on every chat reply got a 401 that
    was only logged. Several calls at once refresh it once (a refresh token works once)."""
    w = window
    t = connected(qapp, w, monkeypatch)
    t.dead.add("tok")
    n = len(asked(t, "rewards"))
    t.link.handle(chat_line("!sounds", badges=("moderator",)))
    t.link.handle(chat_line("!sounds", badges=("moderator",)))
    t.link.refresh_rewards()
    assert process_events(qapp, lambda: len(asked(t, "rewards")) >= n + 1
                          and w.cfg.twitch_token == "tok2")
    process_events(qapp, lambda: False, timeout=0.2)
    assert asked(t, "refresh") == [("refresh", "ref")]
    assert len(asked(t, "send_chat")) == 3                  # refused, again, the second one
    assert (w.cfg.twitch_token, w.cfg.twitch_refresh) == ("tok2", "ref2")
    assert t.link.state == twitchlink.ON and not t.link.reply_problem


def test_a_refresh_twitch_refuses_mid_stream_says_signed_out(qapp, window, monkeypatch):
    w = window
    t = connected(qapp, w, monkeypatch)
    t.dead.add("tok")
    t.refresh_fails = twitch.TwitchError("Invalid refresh token", 400)
    told = []   # Settings is shut: the window says it, or the tray when it's hidden there
    monkeypatch.setattr(twitchlink.busy, "toast", lambda mw, text, kind: told.append(text))
    with monkeypatch.context() as m:   # (closing the window needs the real one back)
        m.setattr(w, "tray", types.SimpleNamespace(
            showMessage=lambda title, text, *a: told.append(text)))
        t.link.handle(chat_line("!sounds", badges=("moderator",)))
        assert process_events(qapp, lambda: t.link.state == twitchlink.PROBLEM)
    assert told == [t.link.message]
    assert w.cfg.twitch_token == "" and "signed you out" in t.link.message
    assert t.link._sock is None and not t.link._retry.isActive()


def test_no_internet_while_refreshing_never_signs_out(qapp, window, monkeypatch):
    w = window
    t = connected(qapp, w, monkeypatch)
    t.dead.add("tok")
    t.refresh_fails = twitch.TwitchError("no connection")
    t.link.handle(chat_line("!sounds", badges=("moderator",)))
    assert process_events(qapp, lambda: t.link.reply_problem)
    assert (w.cfg.twitch_token, w.cfg.twitch_refresh) == ("tok", "ref")
    assert t.link.state == twitchlink.ON


def test_the_token_is_checked_every_hour(qapp, window, monkeypatch):
    """Twitch asks every app that stays signed in to validate its token hourly."""
    w = window
    t = connected(qapp, w, monkeypatch)
    assert t.link._hourly.isActive() and t.link._hourly.interval() == 3600 * 1000
    n = len(asked(t, "validate"))
    t.dead.add("tok")
    t.link._hourly.timeout.emit()
    assert process_events(qapp, lambda: w.cfg.twitch_token == "tok2")
    assert len(asked(t, "validate")) > n and len(t.opened) == 1    # the socket stays
    assert process_events(qapp, lambda: t.link._hourly.isActive())
    t.link.stop()
    assert not t.link._hourly.isActive()


def test_reload_rewards_says_when_twitch_didnt_answer(qapp, window, monkeypatch):
    w = window
    t = connected(qapp, w, monkeypatch)
    answers = []
    t.link.rewards_loaded.connect(answers.append)
    t.link.refresh_rewards()
    assert process_events(qapp, lambda: answers) and answers == [""]

    def down(token, uid):
        raise twitch.TwitchError("no connection")
    monkeypatch.setattr(twitch, "rewards", down)
    t.link.refresh_rewards()
    assert process_events(qapp, lambda: len(answers) == 2) and "no connection" in answers[1]
    assert t.link.rewards == ["Honk", "Hydrate"]            # the ones it had stay


def test_twitch_taking_the_permission_back_is_shown(qapp, window, monkeypatch):
    """A revocation was only logged: the card kept saying Connected."""
    w = window
    t = connected(qapp, w, monkeypatch)
    t.message("revocation", {"subscription": {"type": "channel.follow",
                                              "status": "version_removed"}}, mid="v1")
    assert t.link.refused == ["channel.follow"] and t.link.state == twitchlink.ON
    t.dead.add("tok")
    t.refresh_fails = twitch.TwitchError("Invalid refresh token", 400)
    t.message("revocation", {"subscription": {"type": "channel.cheer",
                                              "status": "authorization_revoked"}}, mid="v2")
    assert process_events(qapp, lambda: t.link.state == twitchlink.PROBLEM)
    assert "signed you out" in t.link.message and not t.link.connected


def test_signed_out_by_twitch_shows_on_the_card(qapp, window, monkeypatch):
    from soundboard.features.settings import twitchcard
    w = window
    t = connected(qapp, w, monkeypatch)
    w.setctl.open_settings("remote")
    process_events(qapp, lambda: w.setctl._settings_dlg is not None)
    card = w.setctl._settings_dlg.findChildren(twitchcard.TwitchCard)[0]
    assert card.pill.text() == "Connected"
    t.link._signed_out()
    assert card.start.isVisibleTo(card.card) and not card.on.isVisibleTo(card.card)
    assert card.status.isVisibleTo(card.card) and "signed you out" in card.status.text()


def test_its_own_replies_are_never_read_out(qapp, window, monkeypatch):
    """With chat read aloud, the reply posted as the streamer comes back as a line from
    the streamer. It's skipped by its id, even when it comes before Twitch's answer to
    the post; what the streamer types is read as before."""
    w = window
    t = connected(qapp, w, monkeypatch)
    said = []
    monkeypatch.setattr(streamapi, "_say", lambda mw, text: (said.append(text) or 200, {}))
    streamapi.set_chat_rules(w, {"tts": "everyone", "cooldown": "0", "user_cooldown": "0"})
    me = {"user": "streamer", "uid": "42", "badges": ("broadcaster",)}
    t.sent = "own-1"
    reply = t.link.handle(chat_line("!sounds"))[1]["reply"]
    assert reply
    # back before the post was answered: kept until its id is known
    t.link.handle(chat_line(reply, message_id="own-1", **me))
    t.link.handle(chat_line("hello all", message_id="typed-1", **me))
    assert process_events(qapp, lambda: said)
    assert said == ["streamer says hello all"]
    t.link.handle(chat_line(reply, message_id="own-1", **me))          # and after it
    assert len(said) == 1
    t.link.handle(chat_line(reply, message_id="typed-2", **me))        # typed by hand
    assert len(said) == 2


def test_the_streamers_commands_never_wait_for_a_reply(qapp, window, monkeypatch):
    w = window
    t = connected(qapp, w, monkeypatch)
    t.link.handle(chat_line("!sounds"))
    body = t.link.handle(chat_line("!stop", user="streamer", uid="42",
                                   badges=("broadcaster",), message_id="typed-1"))[1]
    assert body["handled"]


def test_a_reply_twitch_drops_is_told_apart_from_a_sent_one(fake):
    fake.answers[("POST", "/helix/chat/messages")] = (200, {"data": [
        {"message_id": "abc", "is_sent": True, "drop_reason": None}]})
    assert twitch.send_chat("tok", "42", "hi") == "abc"
    fake.answers[("POST", "/helix/chat/messages")] = (200, {"data": [
        {"message_id": "", "is_sent": False,
         "drop_reason": {"code": "msg_duplicate", "message": "Sent twice in 30 seconds"}}]})
    with pytest.raises(twitch.TwitchError) as e:
        twitch.send_chat("tok", "42", "hi")
    assert e.value.code == "msg_duplicate" and "twice" in str(e.value)


def test_a_dropped_reply_shows_until_one_goes_through(qapp, window, monkeypatch):
    w = window
    t = connected(qapp, w, monkeypatch)
    t.sent = twitch.TwitchError("Held for review", 200, "automod_held")
    t.link.handle(chat_line("!sounds", badges=("moderator",)))
    assert process_events(qapp, lambda: t.link.reply_problem == "Held for review")
    assert t.link.state == twitchlink.ON
    t.sent = "msg-2"
    t.link.handle(chat_line("!sounds", badges=("moderator",)))
    assert process_events(qapp, lambda: not t.link.reply_problem)


def test_shared_chat_lines_from_another_channel_do_nothing(qapp, window, monkeypatch):
    """In a Shared Chat Twitch copies the other channels' lines here, badges and all:
    their viewers and mods don't run this board."""
    w = window
    t = connected(qapp, w, monkeypatch)
    for cid, user in (("99", "Them"), ("99", "Theirmod")):
        status, body = t.link.handle(chat_line(
            "!sound airhorn", user=user, badges=("moderator",), source_broadcaster_user_id=cid))
        assert status == 200 and not body["handled"]
    assert w.played == [] and not asked(t, "send_chat")
    # this channel's own lines, in a shared chat or not
    assert t.link.handle(chat_line("!sound airhorn", badges=("moderator",),
                                   source_broadcaster_user_id=None))[1]["handled"]
    assert t.link.handle(chat_line("!sound airhorn", badges=("moderator",),
                                   source_broadcaster_user_id="42"))[1]["handled"]


def test_an_event_already_listened_to_isnt_refused(fake):
    """Asked again after a token refresh half-way: 409 means it's there already."""
    fake.answers[("POST", "/helix/eventsub/subscriptions")] = (409, {"message": "exists"})
    assert twitch.subscribe("tok", "42", "s") == []


# --------------------------------------------------------------------------- the card's rows

@pytest.fixture
def card(qapp, window, monkeypatch):
    """The connected card on Settings > Remote, with two rewards and two categories."""
    from soundboard.features.settings import twitchcard
    w = window
    monkeypatch.setattr(w.twitch, "apply", lambda: None)
    w.cfg.twitch_token, w.cfg.twitch_login, w.cfg.twitch_user_id = "tok", "streamer", "42"
    w.cfg.categories = ["Memes", "Music"]
    w.cfg.sounds[0].tags = ["Memes"]
    w.said = []
    w.voice.speech.ctl.say = w.said.append
    w.twitch.rewards = ["Honk", "Hydrate"]
    w.twitch.state = twitchlink.ON
    w.setctl.open_settings("remote")
    process_events(qapp, lambda: w.setctl._settings_dlg is not None)
    return w.setctl._settings_dlg.findChildren(twitchcard.TwitchCard)[0]


def pick(box, data):
    box.setCurrentIndex(box.findData(data))
    assert box.currentData() == data
    box.activated.emit(box.currentIndex())


def test_every_alert_twitch_sends_is_on_the_card(card, window):
    from soundboard.features.settings import twitchrules
    assert list(card.alert_pickers) == ["follow", "sub", "resub", "gift_sub", "cheer", "raid",
                                        "hype_train"]
    sent = {streamapi.canonical(kind) for kind, _v, _k in twitch.SUBSCRIPTIONS}
    assert set(card.alert_pickers) <= sent
    pick(card.alert_pickers["resub"], twitchrules.CATEGORY + "Memes")
    assert twitchrules.rule_for(window, "resub")["category"] == "Memes"
    window.twitch.handle(notification("channel.subscription.message", {
        "user_name": "Ann", "cumulative_months": 9, "message": {"text": "hi"}}))
    assert window.played == ["s0"]
    pick(card.alert_pickers["hype_train"], "Airhorn")
    window.twitch.handle(notification("channel.hype_train.begin", {
        "id": "h1", "total": 500, "level": 1}))
    assert window.played == ["s0", "s1"]


def test_testing_an_alert(card, window, monkeypatch):
    w, rows = window, card.alert_rows
    key = ("raid", "", 0.0)
    assert not rows.tests[key].isEnabled()                 # nothing set: nothing to test
    pick(card.alert_pickers["raid"], "Airhorn")
    assert rows.tests[key].isEnabled()
    rows.tests[key].click()
    assert w.played == ["s1"]
    # a sound deleted since: it says why nothing played
    told = []
    from soundboard.features.settings import twitchrules
    monkeypatch.setattr(twitchrules.busy, "toast", lambda _w, text, kind: told.append(kind))
    streamapi.store_rule(w, "raid", {"min": 0, "sound": "Gone"}, {"min": 0})
    w.twitch.changed.emit()
    assert "not found" in rows.rows[key].currentText()
    rows.tests[key].click()
    assert told == ["error"] and w.played == ["s1"]


def test_more_options_adds_a_line(card, window, monkeypatch):
    from soundboard.features.settings import twitchrules
    w, rows = window, card.reward_rows
    key = ("redeem", "Honk", 0.0)
    rows.more[key].click()
    dlg = rows.dialog
    assert dlg.windowTitle() == "Honk" and dlg.low is None and dlg.btn_remove is None
    dlg.line.setText("  {user} honked  ")
    assert dlg.btn_test.isEnabled()
    dlg.btn_test.click()                                   # the draft, before it's saved
    assert w.said == ["TestViewer honked"] and twitchrules.rule_for(w, "redeem", "Honk") is None
    dlg.reject()
    assert twitchrules.rule_for(w, "redeem", "Honk") is None
    rows.more[key].click()
    rows.dialog.line.setText("{user} honked")
    rows.dialog.btn_save.click()
    assert twitchrules.rule_for(w, "redeem", "honk") == {
        "min": 0.0, "reward": "Honk", "say": "{user} honked"}
    assert rows.words[key].text() == "Says “{user} honked”"
    rows.more[key].click()
    toasts = []
    monkeypatch.setattr(twitchrules.busy, "toast",
                        lambda _w, text, *_a, **kw: toasts.append((text, kw["action"])))
    rows.dialog.btn_remove.click()
    assert twitchrules.rule_for(w, "redeem", "Honk") is None and rows.words[key].text() == ""
    [(text, (undo, put_back))] = toasts
    assert (text, undo) == ("Removed “Honk”.", "Undo")
    put_back()
    assert rows.words[key].text() == "Says “{user} honked”"


def test_the_rows_fit_a_narrow_card(card, window):
    from soundboard.features.settings import twitchrules
    streamapi.set_alerts(window, {"type": "cheer", "min": "500", "sound": "Boom", "say": "Wow!"})
    card.refresh()
    lists = [card.reward_rows, card.alert_rows]
    boxes = [b for r in lists for b in r.rows.values()]
    names = [n for r in lists for n in r.names]
    words = card.alert_rows.words[("cheer", "", 500.0)]
    for room in (900, 560, 390, 340, 280, 250):
        twitchrules.fit_rows(lists, room)
        [box_w] = {b.width() for b in boxes}               # both lists in the same columns
        [name_w] = {n.width() for n in names}
        icons = 3 if room >= 340 else 2                    # no Test: More options has it
        assert name_w + box_w + icons * twitchrules.SMALL + (icons + 1) * twitchrules.GAP <= room
        assert name_w >= twitchrules.NAME_MIN and box_w >= 80
        assert {b.isHidden() for r in lists for b in r.tests.values()} == {icons == 2}
        if room != 560:                                    # (there it depends on the font)
            assert words.isHidden() == (room < 560)        # no "S…": it's in the tooltip
    assert "Wow!" in card.alert_rows.more[("cheer", "", 500.0)].toolTip()
    uicheck.assert_breathing_room(card.card)


def test_bigger_cheers_get_their_own_row(card, window):
    w, rows = window, card.alert_rows
    pick(card.alert_pickers["cheer"], "Boom")
    rows.add_cheer.click()
    dlg = rows.dialog
    assert dlg.low.value() == 100
    dlg.low.setValue(0)                                    # taken by the first row
    pick(dlg.box, "Airhorn")
    dlg.btn_save.click()
    assert not dlg.error.isHidden() and len(streamapi.alert_rules(w)["cheer"]) == 1
    dlg.low.setValue(500)
    dlg.btn_save.click()
    big = ("cheer", "", 500.0)
    assert rows.rows[big].currentData() == "Airhorn"
    for bits in (499, 500):
        w.twitch.handle(notification("channel.cheer", {"user_name": "Ann", "bits": bits}))
    assert w.played == ["s0", "s1"]
    rows.edit(big, "Cheer")
    rows.dialog.low.setValue(1000)                         # moved, not copied
    rows.dialog.btn_save.click()
    assert [r["min"] for r in streamapi.alert_rules(w)["cheer"]] == [0, 1000]
    pick(rows.rows[("cheer", "", 1000.0)], "")
    assert ("cheer", "", 1000.0) not in rows.rows


def test_rules_set_with_the_api_show_and_survive_an_edit(card, window, monkeypatch):
    from soundboard.features.settings import twitchrules
    w = window
    w.tabctl.tab_on = lambda name: True
    streamapi.set_alerts(w, {"type": "raid", "min": "50", "voice": "Robot",
                             "voice_seconds": "12.5", "say": "Hi", "on": "0"})
    streamapi.set_alerts(w, {"type": "redeem", "sound": "Boom"})                 # any reward
    streamapi.set_alerts(w, {"type": "redeem", "reward": "Old one", "sound": "Boom"})
    w.twitch.changed.emit()
    assert list(card.reward_pickers) == ["Honk", "Hydrate", "", "Old one"]
    rows, key = card.alert_rows, ("raid", "", 50.0)
    assert rows.words[key].text() == "Off · Says “Hi” · Voice: Robot"
    before = dict(twitchrules.rule_for(w, "raid", low=50))
    rows.edit(key, "Raid")
    assert rows.dialog.voice.isChecked() and not rows.dialog.on.isChecked()
    rows.dialog.btn_save.click()                           # nothing touched: nothing changed
    assert twitchrules.rule_for(w, "raid", low=50) == {
        k: v for k, v in before.items() if v != ""}
    rows.edit(key, "Raid")
    rows.dialog.voice.setChecked(False)
    rows.dialog.on.setChecked(True)
    rows.dialog.btn_save.click()
    assert twitchrules.rule_for(w, "raid", low=50) == {"min": 50.0, "say": "Hi"}


def test_the_chat_rules_dialog(card, window):
    w = window
    streamapi.set_chat_rules(w, {"cooldown": "2.5", "prefix": "?", "reply_list": "Mine: {list}"})
    card.btn_rules.click()
    dlg = card.chat_dialog
    dlg.btn_save.click()
    assert w.cfg.api_stream["chat"] == {"cooldown": 2.5, "prefix": "?",
                                        "reply_list": "Mine: {list}"}   # nothing touched
    card.btn_rules.click()
    dlg = card.chat_dialog
    dlg.roles["say"].setCurrentIndex(dlg.roles["say"].findData("subs"))
    dlg.roles["tts"].setCurrentIndex(dlg.roles["tts"].findData("mods"))
    dlg.each.setValue(60)
    dlg.category.setCurrentIndex(dlg.category.findData("Memes"))
    dlg.blocked.setText("Bad, worse thing ,")
    dlg.btn_save.click()
    rules = streamapi.chat_rules(w)
    assert (rules["say"], rules["tts"], rules["user_cooldown"], rules["cooldown"]) == (
        "subs", "mods", 60, 2.5)
    assert rules["category"] == "Memes" and rules["blocked"] == ["bad", "worse thing"]
    assert rules["prefix"] == "?" and rules["reply_list"] == "Mine: {list}"
    # chat's category deleted since: shown as such, and it doesn't stop a save
    w.cfg.categories = ["Music"]
    card.btn_rules.click()
    dlg = card.chat_dialog
    assert "not found" in dlg.category.currentText()
    dlg.all.setValue(9)
    dlg.btn_save.click()
    assert streamapi.chat_rules(w)["cooldown"] == 9


def test_signed_in_before_hype_trains_goes_on_and_can_reconnect(qapp, window, monkeypatch):
    """The sign-in people have doesn't allow hype trains: nothing breaks, the row offers to
    connect again, and the new sign-in replaces the old one's socket."""
    from soundboard.features.settings import twitchcard
    w = window
    monkeypatch.setattr(twitchcard.QDesktopServices, "openUrl", lambda url: True)
    t = Link(w, monkeypatch)
    t.scopes = tuple(s for s in twitch.SCOPES if s != twitch.HYPE_TRAIN)
    w.cfg.twitch_token, w.cfg.twitch_refresh, w.cfg.twitch_user_id = "old", "ref", "42"
    w.cfg.twitch_login = "streamer"
    t.link.apply()
    assert process_events(qapp, lambda: t.opened)
    t.welcome()
    assert process_events(qapp, lambda: t.link.state == twitchlink.ON and t.link.rewards)
    assert not t.link.hype_trains and not t.link.refused and not t.link.message
    w.setctl.open_settings("remote")
    process_events(qapp, lambda: w.setctl._settings_dlg is not None)
    card = w.setctl._settings_dlg.findChildren(twitchcard.TwitchCard)[0]
    assert card.pill.text() == "Connected" and "hype_train" not in card.alert_pickers
    old = t.link._sock
    t.scopes = twitch.SCOPES
    card.btn_again.click()
    assert process_events(qapp, lambda: card.signing_in)
    assert card.signin.isVisibleTo(card.card) and not card.on.isVisibleTo(card.card)
    assert process_events(qapp, lambda: len(t.opened) == 2)
    assert ("drop", old) in t.calls and w.cfg.twitch_token == "tok"
    t.welcome("sess-2")
    assert process_events(qapp, lambda: t.link.state == twitchlink.ON)
    assert twitch.HYPE_TRAIN in t.asked_scopes and "hype_train" in card.alert_pickers


def test_hype_trains_are_only_asked_for_when_the_sign_in_allows_them(fake):
    old = frozenset(s for s in twitch.SCOPES if s != twitch.HYPE_TRAIN)
    assert twitch.subscribe("tok", "42", "s", old) == []
    asked_for = [json.loads(c[2]) for c in fake.calls]
    assert "channel.hype_train.begin" not in [b["type"] for b in asked_for]
    fake.calls.clear()
    twitch.subscribe("tok", "42", "s", frozenset(twitch.SCOPES))
    hype = next(b for b in (json.loads(c[2]) for c in fake.calls)
                if b["type"] == "channel.hype_train.begin")
    assert hype["version"] == "2" and hype["condition"] == {"broadcaster_user_id": "42"}
