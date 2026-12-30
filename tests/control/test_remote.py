"""The local control API (soundboard.control.api.remote): a real server on a free 127.0.0.1 port,
driven over HTTP while the Qt event loop answers."""
import http.client
import json
import re
import socket
import threading
import time

import numpy as np
import pytest

from conftest import process_events
from soundboard.control.api import remote
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)

TOKEN = "test-token-123"


@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


def call(qapp, ctl, path, headers=None, method="GET", host=None):
    """Make the request on a thread, spinning Qt until it's answered."""
    out = {}

    def run():
        c = http.client.HTTPConnection(remote.HOST, ctl.port, timeout=5)
        h = dict(headers or {})
        if host is not None:
            h["Host"] = host
        c.request(method, path, headers=h)
        r = c.getresponse()
        out["status"], out["body"] = r.status, json.loads(r.read() or b"null")
        c.close()
    t = threading.Thread(target=run)
    t.start()
    assert process_events(qapp, lambda: not t.is_alive())
    return out["status"], out["body"]


def post(qapp, ctl, path, body: str, headers):
    """A POST with `body`, on a thread, spinning Qt until it's answered."""
    out = {}

    def run():
        c = http.client.HTTPConnection(remote.HOST, ctl.port, timeout=5)
        c.request("POST", path, body=body.encode(), headers={k: v for k, v in headers.items()
                                                             if v})
        r = c.getresponse()
        out["status"], out["body"] = r.status, json.loads(r.read() or b"null")
        c.close()
    t = threading.Thread(target=run)
    t.start()
    assert process_events(qapp, lambda: not t.is_alive())
    return out["status"], out["body"]


@pytest.fixture
def ctl(qapp):
    calls = []

    def dispatch(action, params):
        calls.append((action, params))
        return 200, {"ok": action}
    c = remote.RemoteControl(dispatch)
    assert c.start(0, TOKEN) and c.port
    c.calls = calls
    yield c
    c.stop()
    assert not c.running


def test_needs_the_token_every_way_it_can_be_sent(qapp, ctl):
    assert call(qapp, ctl, "/api/status")[0] == 401
    assert call(qapp, ctl, "/api/status?token=wrong")[0] == 401
    assert call(qapp, ctl, f"/api/status?token={TOKEN}") == (200, {"ok": "status"})
    assert call(qapp, ctl, "/api/status", {"X-Token": TOKEN})[0] == 200
    assert call(qapp, ctl, "/api/pause", {"Authorization": f"Bearer {TOKEN}"},
                method="POST")[0] == 200
    assert [a for a, _ in ctl.calls] == ["status", "status", "pause"]
    assert all("token" not in p for _, p in ctl.calls)   # never passed on


def test_refuses_other_hosts_and_unknown_endpoints(qapp, ctl):
    auth = {"X-Token": TOKEN}
    assert call(qapp, ctl, "/api/status", auth, host="evil.example.com")[0] == 403
    assert call(qapp, ctl, "/api/status", auth, host=f"localhost:{ctl.port}")[0] == 200
    status, body = call(qapp, ctl, "/api/format-disk", auth)
    assert status == 404 and "/api/play" in body["endpoints"]
    assert not any(a == "format-disk" for a, _ in ctl.calls)


def test_a_taken_port_is_reported(qapp, ctl):
    other = remote.RemoteControl(lambda a, p: (200, {}))
    assert not other.start(ctl.port, TOKEN) and "in use" in other.error
    assert not other.running


@pytest.mark.windows   # Windows takes a just-closed port again at once
def test_the_server_sleeps_until_asked_and_stops_at_once(qapp, monkeypatch):
    """It used to wake 4 times a second to see whether it should stop; now it waits
    for a connection, and stopping wakes it straight away, so the same port can be
    taken again at once (a restart with a new key)."""
    looks = []
    real = remote._Server.service_actions
    monkeypatch.setattr(remote._Server, "service_actions",
                        lambda self: looks.append(1) or real(self))
    c = remote.RemoteControl(lambda a, p: (200, {}))
    assert c.start(0, TOKEN)
    port = c.port
    time.sleep(0.6)
    assert looks == []                                  # nothing came: still asleep
    assert call(qapp, c, f"/api/status?token={TOKEN}")[0] == 200
    t0 = time.monotonic()
    c.stop()
    assert time.monotonic() - t0 < 0.5 and not c.running
    assert c.start(port, TOKEN) and c.port == port
    c.stop()


def test_a_client_that_goes_quiet_is_dropped(qapp, monkeypatch):
    monkeypatch.setattr(remote, "IDLE_S", 0.3)
    c = remote.RemoteControl(lambda a, p: (200, {}))
    assert c.start(0, TOKEN)
    try:
        assert c._server.daemon_threads      # a stuck handler can't hold up quitting
        s = socket.create_connection((remote.HOST, c.port), timeout=5)
        s.sendall(b"GET /api/status HTTP/1.1\r\n")          # ...and never finishes
        t0 = time.monotonic()
        assert s.recv(1024) == b""                          # the server hung up
        assert time.monotonic() - t0 < 4
        s.close()
    finally:
        c.stop()


def test_window_endpoints(qapp, window):
    w = window
    for sid in ("s0", "s1"):
        w.audio[sid] = np.zeros((480, 2), np.float32)
    played, stopped = [], []
    w.playctl.play = played.append
    w.engine.stop = stopped.append
    d = lambda action, **p: remote.dispatch(w, action, p)   # noqa: E731
    status, sounds = d("sounds")
    assert status == 200 and [s["name"] for s in sounds] == ["Boom", "Airhorn"]
    assert d("play", name="airhorn") == (200, {"playing": "s1", "name": "Airhorn"})
    assert d("play", id="s0")[0] == 200 and played == ["s1", "s0"]
    assert d("play", name="nope")[0] == 404 and d("play")[0] == 400
    assert d("stop", id="s1") == (200, {"stopped": "s1"}) and stopped == ["s1"]
    assert d("random")[0] == 200 and played[-1] in ("s0", "s1")
    assert d("random", category="Nope")[0] == 404
    assert d("categories") == (200, [])
    assert d("status")[1]["version"]


def test_phone_orders_and_playback(window, monkeypatch):
    def call(action, **params):
        return remote.dispatch(window, action, params)

    window.cfg.pad_sort = "name"
    state = call("status", pads="1")[1]
    data = call("sounds", orders="1")[1]
    assert state["pad_sort"] == "name"
    assert data["library_revision"] == state["library_revision"]
    assert [s["name_rank"] for s in data["sounds"]] == [1, 0]
    assert [s["newest_rank"] for s in data["sounds"]] == [1, 0]
    window.cfg.sounds[0].plays += 1
    assert call("status", pads="1")[1]["library_revision"] != data["library_revision"]
    monkeypatch.setattr(window.engine, "playing", lambda: {"s0": (0.2, True)})
    assert call("status", pads="1")[1]["paused_ids"] == ["s0"]
    calls = []
    monkeypatch.setattr(window.engine, "seek", lambda sid, at: calls.append((sid, at)) or True)
    monkeypatch.setattr(window.engine, "set_paused", lambda sid, on: calls.append((sid, on)))
    for bad in ("nan", "1.3", "-1", "abc"):
        assert call("seek", id="s0", at=bad)[0] == 400
    assert call("seek", id="s1", at="0.1")[0] == 409
    assert call("seek", id="s0", at="0.5")[0] == 200
    assert call("pause", id="s0", on="0")[0] == 200
    assert calls == [("s0", 0.5), ("s0", False)]


def test_phone_queue_edits(window, monkeypatch):
    ctl = window.playctl
    ctl._queue = ["s0", "s1", "s0"]
    played = []
    monkeypatch.setattr(ctl, "play", lambda sid, now: played.append(sid))
    monkeypatch.setattr(window.cachectl, "playable", lambda sid: True)

    def revision():
        return remote.dispatch(window, "status", {"pads": "1"})[1]["queue_revision"]

    def change(edit, i, rev):
        return remote.dispatch(window, "queue", {"edit": edit, "index": str(i),
                                                "revision": rev, "id": "s0"})[0]

    old = revision()
    assert change("up", 0, old) == 400
    assert change("down", 0, old) == 200
    assert ctl._queue == ["s1", "s0", "s0"]
    assert change("remove", 2, old) == 409
    assert change("remove", 1, revision()) == 200
    assert change("play", 1, revision()) == 200
    assert played == ["s0"] and ctl._queue == ["s1"]
    ctl._queue = ["deleted", "s0", "s1"]
    assert change("remove", 0, revision()) == 200
    assert ctl._queue == ["deleted", "s1"]


def test_status_says_whether_hotkeys_are_on(qapp, window):
    # a Stream Deck key showing the hotkeys switch reads it from here
    w = window
    d = lambda action, **p: remote.dispatch(w, action, p)   # noqa: E731
    w.hkctl.set_hotkeys_on(True)
    assert d("status")[1]["hotkeys"] is True
    assert d("hotkeys", on="0") == (200, {"hotkeys": False})
    assert d("status")[1]["hotkeys"] is False


def test_pause_on_sets_instead_of_flipping(qapp, window):
    w = window
    state = {"paused": False}
    w.engine.playing = lambda: {"s0": (0.3, state["paused"])}

    def pause_all(on=None):
        state["paused"] = (not state["paused"]) if on is None else on
        return state["paused"]
    w.engine.pause_all = pause_all
    d = lambda action, **p: remote.dispatch(w, action, p)   # noqa: E731
    assert d("pause", on="1") == (200, {"paused": True})
    assert d("pause", on="1") == (200, {"paused": True})     # already paused: stays
    assert d("status")[1]["paused"]
    assert d("pause", on="0") == (200, {"paused": False})
    assert d("pause", on="0") == (200, {"paused": False})
    assert d("pause") == (200, {"paused": True})              # no on=: flips
    assert d("pause", on="toggle") == (200, {"paused": False})
    assert d("pause", on="maybe") == (400, remote.BAD_ON)

def test_a_ringing_watch_alarm_shows_as_its_pad_and_stops_with_it(qapp, window):
    from soundboard.features.triggers import triggershost
    assert remote.RING == triggershost.RING
    w = window
    ring = f"s0{remote.RING}trigger1"
    w.engine.playing = lambda: {ring: (0.3, False)}
    stopped = []
    w.engine.stop = stopped.append
    d = lambda action, **p: remote.dispatch(w, action, p)   # noqa: E731
    assert d("status")[1]["playing"] == ["s0"]
    assert [s["playing"] for s in d("sounds")[1]] == [True, False]
    assert d("stop", id="s0") == (200, {"stopped": "s0"}) and stopped == ["s0", ring]
    stopped.clear()
    d("stop", id="s1")                   # another pad: the alarm rings on
    assert stopped == ["s1"]


def test_window_starts_it_only_when_turned_on(qapp, window):
    w = window
    assert not w.remote.running and w.cfg.api_token == ""
    w.cfg.api_enabled, w.cfg.api_port = True, 0
    assert w.remctl.apply_remote() == "" and w.remote.running
    assert len(w.cfg.api_token) >= 24                    # made on first use
    w.cfg.api_enabled = False
    w.remctl.apply_remote()
    assert not w.remote.running


def test_a_request_answered_busy_never_runs_later(qapp, ctl, monkeypatch):
    """A Stream Deck that retries on "busy" mustn't get the sound played twice."""
    monkeypatch.setattr(remote, "ANSWER_S", 0.2)
    out = {}

    def run():
        c = http.client.HTTPConnection(remote.HOST, ctl.port, timeout=5)
        c.request("GET", "/api/stop", headers={"Authorization": f"Bearer {TOKEN}"})
        out["status"] = c.getresponse().status
        c.close()
    t = threading.Thread(target=run)
    t.start()
    t.join(5)                  # the UI thread is "busy": no events processed meanwhile
    assert out["status"] == 503
    process_events(qapp, lambda: False, timeout=0.3)
    assert ctl.calls == []


def test_start_up_waits_answer_requests_and_nothing_else(qapp, ctl):
    """Behind Windows' own loading screen nothing handles events: the update check as
    the app starts still answers a Stream Deck press at once (remote.answer_waiting),
    without running timers or anything else early."""
    from PySide6.QtCore import QTimer

    from soundboard.ui.window.updatecontrol import UpdateControl
    fired = []
    QTimer.singleShot(0, lambda: fired.append(1))
    out = {}

    def press():
        c = http.client.HTTPConnection(remote.HOST, ctl.port, timeout=5)
        c.request("GET", "/api/stop", headers={"Authorization": f"Bearer {TOKEN}"})
        out["status"] = c.getresponse().status
        c.close()
    t = threading.Thread(target=press)
    t.start()
    end = time.monotonic() + 2.5   # a slow GitHub
    assert UpdateControl._wait(lambda: t.join(2.5), lambda: time.monotonic() > end, "test")
    assert out.get("status") == 200 and ctl.calls == [("stop", {})]
    assert not fired   # (the event loop's own, later)
    process_events(qapp, lambda: bool(fired))


def test_a_port_out_of_range_is_reported_not_raised(qapp):
    c = remote.RemoteControl(lambda a, p: (200, {}))
    assert not c.start(70000, TOKEN) and "isn't a valid port" in c.error
    assert not c.running


def test_help_lists_every_endpoint(qapp, window):
    status, body = remote.dispatch(window, "help", {})
    assert status == 200 and set(body["endpoints"]) == {f"/api/{a}" for a in remote.ACTIONS}
    assert remote.ACTIONS == tuple(remote.ENDPOINTS)


def test_window_streamer_endpoints(qapp, window):
    """The hotkey actions a streamer wants on a button: live / mute, voice, mic, volume,
    category, last sound, and the answers when a name is wrong."""
    w = window
    w.audio["s1"] = np.zeros((480, 2), np.float32)
    played = []
    w.playctl.play = played.append
    d = lambda action, **p: remote.dispatch(w, action, p)   # noqa: E731

    assert d("last") == (404, {"error": "nothing has played yet"})
    w.playctl._last_sid = "s1"
    assert d("last")[0] == 200 and played == ["s1"]

    status, body = d("play", name="airhron")
    assert status == 404 and body["did_you_mean"] == ["Airhorn"]

    live = bool(w.engine.sending)
    assert d("live") == (200, {"live": not live})            # no on=: toggle
    assert d("live", on="1") == (200, {"live": True}) and w.btn_air.isChecked()
    assert d("live", on="0") == (200, {"live": False}) and not w.engine.sending
    assert d("live", on="maybe")[0] == 400
    d("live", on="1")

    assert d("voice", on="on")[1]["voice"] is True
    assert d("voice", on="off")[1]["voice"] is False
    mic = bool(w.cfg.mic_enabled)
    assert d("mic", on="toggle") == (200, {"mic": not mic})
    d("mic", on="1" if mic else "0")

    assert d("volume", set="40") == (200, {"volume": 40})
    assert d("volume", step="up") == (200, {"volume": 50})
    assert d("volume", step="down")[1] == {"volume": 40}
    assert d("volume", set="loud")[0] == 400 and d("volume")[0] == 400
    assert d("volume", set="-5")[1] == {"volume": 0}
    top = w.vol_sound.spin.maximum()     # the help and errors give the real range
    assert d("volume", set="99999")[1] == {"volume": top}
    assert f"0-{top}" in remote.ENDPOINTS["volume"] and f"0-{top}" in remote.__doc__
    assert f"0-{top}" in remote.ENDPOINTS["radio_volume"]   # same kind of box
    assert f"0-{top}" in d("volume")[1]["error"]
    d("volume", set="0")

    w.catctl.new_category(name="Memes")
    assert d("category", name="memes") == (200, {"category": "Memes"})
    assert d("category", name="") == (200, {"category": ""})
    assert d("category", name="Nope")[0] == 404
    assert d("category", step="sideways")[0] == 400 and d("category")[0] == 400

    s = d("status")[1]
    assert {"live", "voice", "mic", "volume", "paused"} <= set(s) and s["volume"] == 0


def test_setup_prompt_holds_the_api_and_the_sounds_but_the_key_only_if_asked(window):
    cfg = window.cfg
    cfg.api_token = "secret-key-xyz"
    p = remote.setup_prompt(cfg, 7474)
    assert "secret-key-xyz" not in p and remote.KEY_PLACEHOLDER in p
    assert "http://127.0.0.1:7474" in p and "/api/play?name=Boom" in p
    assert "- Airhorn" in p and all(f"/api/{a}" in p for a in remote.ACTIONS)
    assert "Streamer.bot" in p and "Stream Deck" in p
    p = remote.setup_prompt(cfg, 7474, cfg.api_token)
    assert "token=secret-key-xyz" in p and remote.KEY_PLACEHOLDER not in p


def test_setup_prompts_random_link_names_only_a_real_category(window):
    cfg = window.cfg
    cfg.categories = []   # a made-up "Memes" there answered 404
    p = remote.setup_prompt(cfg, 7474)
    assert "/api/random?category=&token=" in p and "category=Memes" not in p
    cfg.categories = ["Game sounds"]
    assert "/api/random?category=Game%20sounds&token=" in remote.setup_prompt(cfg, 7474)


@pytest.fixture
def served(qapp, window):
    """The real window with its control API on: get(path) -> (status, body) over HTTP."""
    w = window
    w.cfg.api_enabled, w.cfg.api_port = True, 0
    assert w.remctl.apply_remote() == ""
    auth = {"X-Token": w.cfg.api_token}
    yield lambda path: call(qapp, w.remote, path, auth)
    w.cfg.api_enabled = False
    w.remctl.apply_remote()


def _clean_mic_there(w, monkeypatch):
    """As if RNNoise were in this copy."""
    monkeypatch.setattr(w.clean_mic, "ok", True)
    monkeypatch.setattr(w.clean_mic.chain, "set_clean",
                        lambda on, strength="normal", opts=None: None)


def _links(prompt: str, base: str) -> list[str]:
    """Every link with a query in the AI prompt, as a path."""
    return [m.rstrip(".,;)") for m in re.findall(re.escape(base) + r"(/api/[^\s]+)", prompt)]


def test_every_link_in_the_ai_prompt_works_when_opened(qapp, window, served, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from soundboard.features.radio.radio import Station
    w = window
    w.cfg.categories = ["Game sounds"]
    w.cfg.sounds[0].tags = ["Game sounds"]
    for m in w.cfg.sounds:
        w.audio[m.id] = np.zeros((480, 2), np.float32)
    said = []
    monkeypatch.setattr(w.voice.speech.ctl, "say", said.append)
    QApplication.clipboard().setText("copied words")
    r = w.tabctl.load_tab("radio")
    monkeypatch.setattr(r, "play", lambda s: None)
    r.cfg.radio["last"] = Station("u1", "Jazz FM", "http://radio.example.com/x").to_saved()
    _clean_mic_there(w, monkeypatch)
    prompt = remote.setup_prompt(w.cfg, w.remote.port, w.cfg.api_token,
                                 remote.voice_names(w))
    links = _links(prompt, f"http://127.0.0.1:{w.remote.port}")
    assert len(links) >= 20
    for path in links:
        status, body = served(path)
        assert status == 200, (path, body)
        assert "warning" not in body and not body.get("problems"), (path, body)


def test_a_bot_set_up_from_the_ai_prompt_knows_a_mod(qapp, window, served, monkeypatch):
    """The chat link had its roles after message=, where they're never believed: every
    mod counted as a viewer."""
    prompt = remote.setup_prompt(window.cfg, window.remote.port, window.cfg.api_token)
    chat = [p for p in _links(prompt, f"http://127.0.0.1:{window.remote.port}")
            if p.startswith("/api/chat?")]
    assert chat
    for path in chat:
        path = re.sub(r"mod=[^&]*", "mod=True", path)   # as Streamer.bot fills it in
        path = re.sub(r"message=[^&]*", "message=!stop", path)
        status, body = served(path)
        assert status == 200 and body["handled"] and "warning" not in body, (path, body)


def test_the_prompt_and_help_put_a_viewers_words_last_and_encoded(window):
    prompt = remote.setup_prompt(window.cfg, 7474)
    assert "%rawInput%" not in prompt and "%rawInputUrlEncoded%" in prompt
    for text in (prompt, remote.ENDPOINTS["chat"]):
        for line in re.findall(r"\?[^\s]*message=[^\s]*", text):
            assert not re.search(r"message=.*&(mod|sub|vip|broadcaster|badges|role)=", line), line
    assert remote.ENDPOINTS["chat"].index("mod=") < remote.ENDPOINTS["chat"].index("user=")


def test_the_prompt_offers_the_plugin_and_connect_twitch_first(window):
    p = remote.setup_prompt(window.cfg, 7474)
    assert remote.STREAM_DECK_PLUGIN in p and "Connect Twitch" in p
    assert p.index(remote.STREAM_DECK_PLUGIN) < p.index("System → Website")
    assert p.index("Connect Twitch") < p.index("- Streamer.bot")


def test_skip_repeat_volumes_and_the_mic_switches_over_http(qapp, window, served, monkeypatch):
    """What a hotkey or an always-visible control does, from a button."""
    w = window
    assert served("/api/skip") == (404, {"error": "nothing is playing or waiting"})
    nexts = []
    monkeypatch.setattr(w.playctl, "skip_next", lambda: nexts.append(1))
    w.playctl._queue.append("s1")
    status, body = served("/api/skip")
    assert status == 200 and body["queue"][0]["name"] == "Airhorn" and nexts == [1]
    w.playctl._queue.clear()

    for action, box in (("mic_volume", w.vol_mic), ("headphones_volume", w.vol_mon)):
        assert served(f"/api/{action}?set=40") == (200, {action: 40})
        assert served(f"/api/{action}?step=up") == (200, {action: 50})
        assert box.spin.value() == 50 and served("/api/status")[1][action] == 50
        assert served(f"/api/{action}")[0] == 400
        assert f"0-{box.spin.maximum()}" in remote.ENDPOINTS[action]
    assert w.cfg.mic_vol == w.cfg.mon_vol == 0.5 and w.vol_sound.spin.value() != 50

    _clean_mic_there(w, monkeypatch)
    monkeypatch.setattr(w.clean_mic, "ask_off", lambda *a: pytest.fail("a button can't answer"))
    for action, now in (("repeat", lambda: w.btn_repeat.isChecked()),
                        ("hear_sounds", lambda: w.chk_monitor.isChecked()),
                        ("clean_mic", w.clean_mic.is_on)):
        was = now()
        for on in ("1", "0", "1"):
            assert served(f"/api/{action}?on={on}") == (200, {action: on == "1"})
            assert now() is (on == "1") and served("/api/status")[1][action] is (on == "1")
        assert served(f"/api/{action}") == (200, {action: False})     # no on=: toggle
        assert served(f"/api/{action}?on=maybe")[0] == 400
        served(f"/api/{action}?on={int(was)}")
    monkeypatch.setattr(w.clean_mic, "ok", False)   # a copy without it says so
    assert served("/api/clean_mic?on=1")[0] == 409


def test_all_voices_off_and_the_same_ones_back(qapp, window, served):
    w = window
    voice = remote.voice_names(w)[0]
    from urllib.parse import quote
    assert served(f"/api/voice?name={quote(voice)}")[0] == 200
    off = {"all_voices": False, "voices_on": []}
    on = {"all_voices": True, "voices_on": ["fx"]}
    assert served("/api/all_voices?on=0") == (200, off)
    assert served("/api/all_voices?on=0") == (200, off)       # already off: still remembered
    assert served("/api/all_voices") == (200, on) and w.voice.fx.preset == voice
    assert served("/api/all_voices?on=x")[0] == 400
    served("/api/voice?on=0")


def test_an_ai_voice_by_name(qapp, window, served, monkeypatch):
    w = window
    ai = w.tabctl.load_tab("voice").ai
    monkeypatch.setattr(ai, "ready", lambda: False)          # the add-on isn't in
    assert served("/api/ai_voice") == (200, {"ai_voice": "", "voices": []})
    assert served("/api/ai_voice?on=1")[0] == 409
    monkeypatch.setattr(ai, "voices", [{"id": "nova", "name": "Nova"},
                                       {"id": "bear", "name": "Bear"}])
    monkeypatch.setattr(ai, "ready", lambda: True)
    now = {"on": False, "id": "nova"}
    monkeypatch.setattr(ai, "is_on", lambda: now["on"])
    monkeypatch.setattr(ai, "current_voice", lambda: now["id"])
    monkeypatch.setattr(ai, "use", lambda v: now.update(on=True, id=v))
    monkeypatch.setattr(ai, "stop", lambda: now.update(on=False))
    assert served("/api/ai_voice?name=bear") == (200, {"ai_voice": "Bear"})
    assert served("/api/ai_voice") == (200, {"ai_voice": "Bear", "voices": ["Nova", "Bear"]})
    status, body = served("/api/ai_voice?name=Bare")
    assert status == 404 and body["did_you_mean"] == ["Bear"]
    assert served("/api/ai_voice?on=toggle") == (200, {"ai_voice": ""})
    assert served("/api/ai_voice?on=1") == (200, {"ai_voice": "Bear"})
    assert served("/api/ai_voice?on=maybe")[0] == 400


def test_the_new_actions_are_answered_only_with_the_key(qapp, window, served):
    for a in ("skip", "repeat", "mic_volume", "headphones_volume", "hear_sounds", "clean_mic",
              "all_voices", "ai_voice"):
        assert call(qapp, window.remote, f"/api/{a}?on=1&set=1")[0] == 401


def test_streamer_guide_turns_it_on_and_copies_working_links(qapp, window):
    from PySide6.QtWidgets import QApplication

    from soundboard.features.setup.guides import streamguide
    w = window
    w.cfg.api_port = 0
    g = streamguide.StreamerGuide(w, w)
    try:
        # the Stream Deck step links to the file build.ps1 packs for every release
        from PySide6.QtWidgets import QLabel
        url = streamguide.STREAM_DECK_PLUGIN
        assert url.endswith("/releases/latest/download/com.onionalien.onionboard.streamDeckPlugin")
        assert any(f"href='{url}'" in lbl.text() for lbl in g.findChildren(QLabel))
        assert not g.btn_play.isEnabled() and g.btn_on.isVisibleTo(g)
        g.turn_on()
        assert w.remote.running and w.cfg.api_enabled and not g.btn_on.isVisibleTo(g)
        g.sound.setCurrentText("Airhorn")
        g.btn_play.click()
        url = QApplication.clipboard().text()
        assert url.startswith("http://127.0.0.1:") and "/api/play?name=Airhorn&token=" in url
        assert url.endswith(w.cfg.api_token)
        panic = next(b for b in g.link_btns if b.text() == "Panic mute")
        panic.click()
        assert "/api/live?on=toggle&token=" in QApplication.clipboard().text()
    finally:
        g.close()
        w.cfg.api_enabled = False
        w.remctl.apply_remote()


def test_streamer_guide_says_what_the_app_really_does(qapp, window):
    from PySide6.QtWidgets import QLabel

    from soundboard.features.setup.guides import streamguide
    g = streamguide.StreamerGuide(window, window)
    try:
        steps = [lbl.text() for lbl in g.findChildren(QLabel)]
        # Twitch needs no bot: Connect Twitch does it. YouTube and Kick still do.
        twitch = next(t for t in steps if "Connect Twitch" in t)
        assert "Streamer.bot" not in twitch and "No bot" in twitch
        bot = next(t for t in steps if "Streamer.bot" in t)
        assert "YouTube" in bot and "Kick" in bot and "Twitch" not in bot
        # muted, the plain mic still goes out (engine.mic_only)
        panic = next(t for t in steps if "A panic button" in t)
        assert "nobody hears anything" not in panic
        assert "mic still goes out" in panic and "voice changer" in panic
        deck = next(t for t in steps if "A Stream Deck key" in t)
        for kind in ("stop all", "random", "switches", "voice", "spoken line", "effects",
                     "radio", "program's sound", "pages", "dials"):
            assert kind in deck, kind
        ulanzi = next(t for t in steps if "An Ulanzi deck key" in t)
        assert streamguide.TAURILANZI in ulanzi and "Install from a file" in ulanzi
    finally:
        g.close()


def test_status_says_the_language_the_app_shows(served):
    from soundboard import i18n
    before = i18n.current()
    try:
        for lang in ("en", "de", "zh-CN"):     # what's showing, not a saved choice
            i18n.set_language(lang)
            assert served("/api/status")[1]["language"] == lang
    finally:
        i18n.set_language(before)


def test_the_stream_deck_plugin_has_words_for_the_language_status_says(qapp, window):
    # its keys: status says the language, bin/lang/<language>.json has the label, and
    # key_image draws it
    from pathlib import Path

    from soundboard import i18n
    words = (Path(__file__).parents[2] / "addons/streamdeck"
             / "com.onionalien.onionboard.sdPlugin/bin/lang")
    d = lambda action, **p: remote.dispatch(window, action, p)[1]   # noqa: E731
    before, labels = i18n.current(), {}
    try:
        for shipped in i18n.codes()[1:]:   # (English needs no file)
            i18n.set_language(shipped)
            said = d("status")["language"]
            label = json.loads((words / f"{said}.json").read_text("utf-8"))["Speed"]
            assert d("key_image", control="speed_up", label=label, sub="1.00x")["image"]
            labels[said] = label
    finally:
        i18n.set_language(before)
    assert labels["de"] == "Tempo" and labels["es-419"] == "Velocidad"
    assert {"zh-CN", "zh-TW", "pt-BR"} <= set(labels)


def test_the_real_window_answers_over_http(qapp, window):
    w = window
    w.cfg.api_enabled, w.cfg.api_port = True, 0
    assert w.remctl.apply_remote() == ""
    try:
        auth = {"X-Token": w.cfg.api_token}
        status, body = call(qapp, w.remote, "/api/help", auth)
        assert status == 200 and "/api/live" in body["endpoints"]
        status, body = call(qapp, w.remote, "/api/volume?step=up", auth)
        assert status == 200 and body["volume"] == w.vol_sound.spin.value()
        assert call(qapp, w.remote, "/api/play?name=Nope", auth)[0] == 404
        # a POST's body is the text to say: plain words (AutoHotkey, a Stream Deck
        # plug-in), a JSON string or {"text": …}
        said = []
        w.voice.speech.ctl.say = said.append
        for kind, raw in (("text/plain; charset=utf-8", "héllo & gg 😀"),
                          ("application/json", json.dumps("héllo & gg 😀")),
                          ("application/json", json.dumps({"text": "héllo & gg 😀"})),
                          ("", "héllo & gg 😀")):
            status, body = post(qapp, w.remote, "/api/say", raw, {**auth, "Content-Type": kind})
            assert (status, body) == (200, {"saying": "héllo & gg 😀"}), kind
        assert said == ["héllo & gg 😀"] * 4
        assert post(qapp, w.remote, "/api/say", "[1]",
                    {**auth, "Content-Type": "application/json"})[0] == 400
    finally:
        w.cfg.api_enabled = False
        w.remctl.apply_remote()


def test_live_speed_pitch_and_effects_go_through_the_popup(qapp, window):
    """A phone moves the PC's own sliders: the engine and the â© button follow."""
    w = window
    d = lambda action, **p: remote.dispatch(w, action, p)   # noqa: E731
    s = d("status")[1]
    assert (s["speed"], s["pitch"], s["keep_pitch"], s["effects"]) == (1.0, 0.0, True, {})

    assert d("speed", set="1.5")[1]["speed"] == 1.5 and w.engine.sound_speed == 1.5
    assert d("speed", step="up")[1]["speed"] == 2.0                 # the next quick speed
    assert d("speed", step="up")[1]["speed"] == 2.0                 # the top of the range
    assert d("speed", step="down")[1]["speed"] == 1.5
    assert d("speed", set="9")[1]["speed"] == 2.0                   # no Redline from a phone
    assert d("speed", set="fast")[0] == 400 and d("speed")[0] == 400
    assert d("speed", keep="0")[1]["keep_pitch"] is False and not w.engine.sound_keep_pitch
    assert d("pitch", set="-3")[1]["pitch"] == -3 and w.engine.sound_pitch == -3
    assert d("pitch", step="up")[1]["pitch"] == -2
    assert w.speed_btn.text().startswith("2x -2")      # the PC's button shows it

    assert d("effects", bass="6", echo="5")[1]["effects"] == {"bass": 6.0, "echo": 1.0}
    assert w.engine.sound_fx == {"bass": 6.0, "echo": 1.0}
    assert d("effects", bass="loud")[0] == 400
    body = d("effects")[1]                                         # alone: what there is
    assert "Nightcore" in body["presets"] and body["effects"] == {"bass": 6.0, "echo": 1.0}
    assert {"key": "bass", "label": "Bass", "lo": -12, "hi": 18, "unit": "dB"} in body["knobs"]
    body = d("effects", preset="nightcore")[1]                     # its speed too
    assert body["preset"] == "Nightcore" and w.speed_btn.fx_presets["Nightcore"].isChecked()
    assert (body["speed"], body["keep_pitch"]) == (1.3, False)
    assert d("effects", preset="Nope")[0] == 404
    assert d("effects", reset="1")[1]["effects"] == {}

    d("effects", bass="3")
    s = d("reset")[1]
    assert (s["speed"], s["pitch"], s["effects"]) == (1.0, 0.0, {})
    assert w.engine.sound_speed == 1.0 and w.engine.sound_fx == {}


def test_mode_lists_and_switches_whos_listening(qapp, window):
    w = window
    d = lambda action, **p: remote.dispatch(w, action, p)   # noqa: E731
    st, body = d("mode")
    assert st == 200 and body["mode"] == "off"
    assert {"off", "discord", "steam"} <= {m["key"] for m in body["modes"]}
    assert d("mode", set="Discord")[1]["mode"] == "discord"
    assert w.cfg.dest["mode"] == "discord" and w.engine.dest.key == "discord"
    assert w.mode_btn.currentData() == "advanced"      # one exact mode: Advanced
    assert d("mode", set="steam voice")[1]["mode"] == "steam"         # by its label too
    assert d("mode", set="nope")[0] == 404 and w.cfg.dest["mode"] == "steam"
    s = d("status")[1]
    assert s["mode"] == "steam" and s["mode_label"] == "Steam voice"
    assert s["simple"] == "advanced"
    st, body = d("mode", simple="Clean")
    assert st == 200 and body["simple"] == "clean" and body["mode"] == "off"
    assert {q["key"] for q in body["simples"]} == {"game", "voice", "clean", "advanced"}
    assert d("mode", simple="game")[1]["simple"] == "game" and w.engine.dest.key == "game"
    assert w.mode_btn.currentData() == "game"
    assert d("mode", simple="nope")[0] == 404
    assert "radio" in s and "available" in s["radio"]


def test_voices_say_queue_and_hear(qapp, window):
    """The Voice tab, the play queue and Hear what they hear, from a button."""
    from engine.dsp import voicefx
    w = window
    d = lambda action, **p: remote.dispatch(w, action, p)   # noqa: E731
    st, body = d("voices")
    names = [v["name"] for v in body["voices"]]
    assert st == 200 and names[:len(voicefx.PRESETS)] == list(voicefx.PRESETS)
    assert "Custom" not in names            # My own mix opens a window: not from a button
    st, body = d("voice", name="chipmunk")
    assert st == 200 and body == {"voice": True, "voice_name": "Chipmunk"}
    assert w.voice.fx.btn_power.isChecked() and d("status")[1]["voice_name"] == "Chipmunk"
    st, body = d("voice", name="chipmonk")
    assert st == 404 and body["did_you_mean"][0] == "Chipmunk"   # the closest first
    assert d("voice", on="0")[1]["voice"] is False

    said, stopped = [], []
    w.voice.speech.ctl.say = said.append
    w.voice.speech.ctl.stop_speaking = lambda: stopped.append(True)
    assert d("say", text="  hello   chat ") == (200, {"saying": "hello chat"})
    assert said == ["hello chat"] and "hello chat" in w.voice.speech.said_log.toPlainText()
    assert d("say")[0] == 400 and d("say", text="x" * (remote.SAY_MAX + 1))[0] == 400
    assert d("say", stop="1") == (200, {"stopped": True}) and stopped
    said.clear()
    assert d("say", text="one\n\ntwo") == (200, {"saying": "one\ntwo"}) and said == ["one", "two"]
    assert d("say", again="1") == (200, {"saying": "two"}) and said[-1] == "two"
    from PySide6.QtGui import QGuiApplication
    QGuiApplication.clipboard().setText("copied words")
    assert d("say", clipboard="1") == (200, {"saying": "copied words"})
    QGuiApplication.clipboard().clear()
    assert d("say", clipboard="1")[0] == 409
    assert w.voice.speech.history[-1]["src"] == "api"

    for sid in ("s0", "s1"):
        w.audio[sid] = np.zeros((48000, 2), np.float32)
    assert d("queue") == (200, {"queue": []})
    w.catctl.new_category(name="Memes")
    assert d("queue", category="memes")[0] == 404     # nothing in it yet
    for sid in ("s0", "s1"):
        w.catctl.toggle_tag(sid, "Memes")
    played = []
    w.playctl.play = lambda sid, now=False, after=None: played.append(sid)
    w.playctl._pads_playing = lambda: bool(played)
    st, body = d("queue", category="Memes")
    assert st == 200 and played == ["s0"] and body["queue"] == [{"id": "s1", "name": "Airhorn"}]
    st, body = d("queue", name="boom")
    assert st == 200 and [q["id"] for q in body["queue"]] == ["s1", "s0"]
    assert [q["name"] for q in d("status")[1]["queue"]] == ["Airhorn", "Boom"]
    assert d("queue", name="nope")[0] == 404 and d("queue", category="Nope")[0] == 404
    assert d("queue", clear="1") == (200, {"queue": []})
    played.clear()                                     # nothing playing: it plays at once
    st, body = d("queue", name="boom")
    assert st == 200 and body["playing"] == "s0" and "queued" not in body and body["queue"] == []
    st, body = d("queue", name="airhorn")              # now something is: it waits
    assert st == 200 and body["queued"] == "s1" and "playing" not in body
    d("queue", clear="1")

    assert d("hear", on="1") == (200, {"hear": True}) and w.engine.mic_check
    assert w.btn_check.isChecked() and d("status")[1]["hear"] is True
    assert d("hear") == (200, {"hear": False}) and not w.engine.mic_check
    assert d("hear", on="maybe")[0] == 400

    w.tabctl.set_tab_on("voice", False)
    assert d("voices")[0] == 409 and d("say", text="hi")[0] == 409
    assert d("voice", name="Chipmunk")[0] == 409 and "voice_name" in d("status")[1]


def test_settings_key_show_says_hide_and_turning_off_hides_it(qapp, window):
    from PySide6.QtWidgets import QLineEdit, QPushButton

    from soundboard.features.settings.settings import SettingsDialog
    w = window
    w.cfg.api_port = 0
    d = SettingsDialog(w, "remote")
    try:
        d.remote_on.setChecked(True)
        key = next(e for e in d.findChildren(QLineEdit) if e.accessibleName() == "Key")
        show = next(b for b in d.findChildren(QPushButton) if b.text() == "Show")
        assert key.echoMode() == QLineEdit.Password
        show.click()
        assert key.echoMode() == QLineEdit.Normal and show.text() == "Hide"
        d.remote_on.setChecked(False)                 # off: the key is hidden again
        assert key.echoMode() == QLineEdit.Password and show.text() == "Show"
        assert not show.isChecked()
    finally:
        d.close()
        w.cfg.api_enabled = False
        w.remctl.apply_remote()


def test_a_volume_that_isnt_a_finite_number_is_refused(qapp):
    """?set=inf made round() raise OverflowError: a 500 instead of a 400."""
    from PySide6.QtWidgets import QSpinBox
    spin = QSpinBox()
    spin.setRange(0, 100)
    spin.setValue(40)
    for bad in ("inf", "-inf", "1e999", "nan", "loud"):
        status, _body = remote.set_volume(spin, {"set": bad})
        assert status == 400
    assert spin.value() == 40
    assert remote.set_volume(spin, {"set": "70"}) is None and spin.value() == 70


def test_key_image_draws_the_pad_as_a_stream_deck_key(qapp, window):
    import base64

    from PySide6.QtGui import QImage
    w = window
    d = lambda action, **p: remote.dispatch(w, action, p)   # noqa: E731

    def picture(body):
        assert body["image"].startswith("data:image/png;base64,")
        img = QImage()
        assert img.loadFromData(base64.b64decode(body["image"].split(",", 1)[1]), "PNG")
        return img
    status, body = d("key_image", id="s0")
    assert status == 200 and body["id"] == "s0"
    img = picture(body)
    assert (img.width(), img.height()) == (144, 144)
    assert img.pixelColor(72, 72).alpha() == 255          # the card fills the key
    # a rounded tile: see-through outside the key's curve, all four corners alike
    corners = ((0, 0), (143, 0), (0, 143), (143, 143))
    assert [img.pixelColor(x, y).alpha() for x, y in corners] == [0] * 4
    lit = d("key_image", id="s0", playing="1")[1]
    assert lit["image"] != body["image"]                  # lit up while it plays
    assert picture(d("key_image", name="airhorn", size="9999")[1]).width() == 288
    assert d("key_image", id="nope")[0] == 404
    assert d("key_image", id="s0", size="big")[0] == 400
    # the sound list tells a plugin when to fetch it again
    looks = {s["id"]: s["look"] for s in d("sounds")[1]}
    assert looks["s0"] == body["look"]
    w.meta("s0").color = "#123456"
    assert d("sounds")[1][0]["look"] != body["look"]


def test_key_names_wrap_onto_two_lines(qapp):
    # a key is narrower than a card: one line left "Sad Trom…"
    from PySide6.QtGui import QFont, QFontMetrics

    from soundboard.control.api.keyimage import two_lines
    fm = QFontMetrics(QFont())
    narrow = fm.horizontalAdvance("Sad Trombone") - 1
    assert two_lines("Sad Trombone", fm, narrow) == "Sad\nTrombone"
    assert two_lines("Bruh", fm, 500) == "Bruh"
    long = two_lines("one two three four five six seven", fm, fm.horizontalAdvance("one two"))
    assert long.startswith("one two\n") and long.endswith("…") and long.count("\n") == 1
    assert "\n" not in two_lines("Supercalifragilistic", fm, 20)
    wide = fm.horizontalAdvance
    assert two_lines("🎺🎺🎺 Sad Trom", fm, wide("🎺🎺🎺 Sad") + 1) == "🎺🎺🎺 Sad\nTrom"
    # Japanese and Chinese have no spaces: a line may end between two characters
    assert two_lines("前のカテゴリ", fm, wide("前のカテ") + 1) == "前のカテ\nゴリ"
    assert two_lines("이전 카테고리", fm, wide("이전 카테") + 1).startswith("이전\n")


def test_key_image_draws_stop_random_and_the_switches_as_cards_too(qapp, window):
    from soundboard.control.api import keyimage
    w = window
    d = lambda action, **p: remote.dispatch(w, action, p)   # noqa: E731
    tag = d("status")[1]["keys"]
    for kind in keyimage.CONTROLS:
        status, body = d("key_image", control=kind, on="1")
        assert status == 200 and body["image"].startswith("data:image/png;base64,")
        assert body["on"] is True and body["look"] == tag
    off = d("key_image", control="mic", on="0")[1]
    assert off["on"] is False and off["image"] != d("key_image", control="mic", on="1")[1]["image"]
    d("hotkeys", on="0")                               # no on=: as it is now
    assert d("key_image", control="hotkeys")[1]["on"] is False
    assert d("key_image", control="nope")[0] == 404
    assert d("key_image", control="mic", on="maybe") == (400, remote.BAD_ON)
    plain = d("key_image", control="queue", on="0")[1]["image"]
    labelled = d("key_image", control="queue", on="0", label="Chill", sub="2 queued")[1]
    assert labelled["image"] != plain
    assert d("key_image", control="queue", on="0", color="#12ab34")[1]["image"] != plain
    assert d("key_image", control="queue", on="0", color="red;x")[1]["image"] == plain  # ignored
    ways = {d("key_image", control=f"{k}_{way}", on="0", label="Level", sub="50%")[1]["image"]
            for k in keyimage.LEVELS for way in ("up", "down", "set")}
    assert len(ways) == 9                              # a volume, speed or pitch key says which
    sid = d("sounds")[1][0]["id"]
    half = d("key_image", id=sid, playing="1", progress="0.5")[1]["image"]
    assert half != d("key_image", id=sid, playing="1")[1]["image"]
    assert d("key_image", id=sid, playing="1", progress="nope")[0] == 200
    w.cfg.theme = "Light" if w.cfg.theme != "Light" else "Dark"
    assert d("status")[1]["keys"] != tag               # a plugin draws them again


def test_a_keys_hotkey_shows_even_when_it_is_a_combo(qapp, monkeypatch):
    # a key is always laid out 96 wide, and the board's own rule (a badge only when it
    # takes under 68 % of the footer) left "Ctrl+Alt+7" off every key
    from PySide6.QtGui import QFontMetrics

    from soundboard.control.api import keyimage
    from soundboard.sounds.library import SoundMeta
    from soundboard.ui.kit import widgets
    from soundboard.ui.kit.controls.hotkeypick import pretty_key

    def badge_pixels(hotkey):
        meta = SoundMeta(id="k", name="Airhorn", file="", hotkey=hotkey, duration=2.0)
        img = keyimage._card(meta, False, 144)[0].toImage()
        ink = widgets.pad_colours()["badge"]
        return sum(img.pixelColor(x, y) == ink for x in range(0, 72) for y in range(110, 144))

    assert badge_pixels("") == 0
    pad = widgets.Pad(SoundMeta(id="k", name="Airhorn", file=""), 96)
    fm, width = QFontMetrics(pad._footer()[0]), keyimage.CARD - 20
    # one the board's rule drops but that fits the key's footer (which one depends on
    # the font: CI has no real fonts)
    combo = next(c for c in ("ctrl+alt+7", "alt+a", "ctrl+7", "f12+a")
                 if 0.68 * width < fm.horizontalAdvance(pretty_key(c)) + 12 <= width)
    assert badge_pixels(combo) > 0


def test_a_small_keys_length_is_drawn_bigger(qapp):
    """A 72 px key is the 96 px card drawn smaller: its length was a few pixels high.
    It grows on a small key: its ink is taller than half of a 144 px key's."""
    from soundboard.control.api import keyimage
    from soundboard.sounds.library import SoundMeta
    from soundboard.ui.kit import widgets

    def ink_rows(size):
        """How many pixel rows the footer's right half (the length) has ink in."""
        meta = SoundMeta(id="k", name="Airhorn", file="", duration=12.4)
        img = keyimage._card(meta, False, size)[0].toImage()
        bg = widgets.pad_colours()["card"].lightness()
        top, left = size * 2 // 3, size // 2
        return sum(any(img.pixelColor(x, y).lightness() > bg + 60
                       for x in range(left, size - 2)) for y in range(top, size - 2))

    big, small = ink_rows(144), ink_rows(72)
    assert big > 0
    assert small >= big / 2 * 1.25


def test_status_says_what_changes_the_mic_and_whether_others_can_hear(qapp, window):
    """A phone remote can't tell an AI voice is on, or that nothing reaches others yet,
    from the voice changer's own switch and the Live switch."""
    window.statusctl.setup_state = "missing"
    assert remote.dispatch(window, "status", {})[1]["setup_ok"] is False
    window.statusctl.setup_state = "ok"
    assert remote.dispatch(window, "status", {})[1]["setup_ok"] is True
    assert remote.dispatch(window, "status", {})[1]["voices_on"] == []
    window.voice.ai.is_on = lambda: True
    body = remote.dispatch(window, "status", {})[1]
    assert body["voices_on"] == ["ai"] and body["voice"] is False
    window.tabctl.tab_on = lambda key: key != "voice"   # the Voice tab switched off
    assert remote.dispatch(window, "status", {})[1]["voices_on"] == []


# ------------------------------------------- the user's other devices, over Tailscale
def test_other_devices_get_the_whole_api_but_the_clipboard(qapp, monkeypatch):
    """phone=False: the phone remote's network rules, the control API's keys and bodies."""
    from soundboard.online.network import tailscale
    monkeypatch.setattr(tailscale, "address", lambda: remote.HOST)
    calls = []
    c = remote.RemoteControl(lambda a, p: calls.append((a, p)) or (200, {"ok": a}),
                             away=True, phone=False)
    assert c.lan and not c.phone and c.actions == remote.ACTIONS
    assert not c.peer_ok("fd00::1") and c.peer_ok("fd7a:115c:a1e0::1")
    assert c.start(0, TOKEN)
    try:
        assert call(qapp, c, f"/api/play?name=x&token={TOKEN}")[0] == 200   # a plain link
        assert post(qapp, c, "/api/say", "hello", {"X-Token": TOKEN})[0] == 200
        assert calls == [("play", {"name": "x"}), ("say", {"text": "hello"})]
        assert call(qapp, c, f"/api/say?clipboard=1&token={TOKEN}")[0] == 403
        body = post(qapp, c, "/api/say", '{"clipboard": true}',
                    {"X-Token": TOKEN, "Content-Type": "application/json"})
        assert body[0] == 403 and len(calls) == 2
        for _ in range(remote.FAIL_LIMIT):
            assert call(qapp, c, "/api/status?token=wrong")[0] == 401
        assert call(qapp, c, f"/api/status?token={TOKEN}")[0] == 429        # locked out
    finally:
        c.stop()


def test_the_away_switch_follows_the_settings_and_tailscale(qapp, window, monkeypatch):
    from soundboard.online.network import tailscale
    w = window
    up = [""]
    monkeypatch.setattr(tailscale, "address", lambda: up[0])
    w.cfg.api_port = 0
    try:
        w.cfg.api_away = True
        w.remctl.apply_remote()
        assert not w.remote_away.running          # remote control itself is off
        assert not w.remctl._away_timer.isActive()
        w.cfg.api_enabled = True
        w.remctl.apply_remote()
        assert w.remote.running and not w.remote_away.running
        assert w.remote_away.error == remote.no_tailscale()
        up[0] = remote.HOST                       # Tailscale connects later
        w.remctl._look_for_tailscale()
        assert process_events(qapp, lambda: w.remote_away.running)
        assert w.remote_away.token == w.cfg.api_token
        w.netctl._net_follow()
        line = w.netctl._remote_line()
        assert "Remote control" in line.words and "Tailscale" in line.full   # not "Phone remote on"
        up[0] = ""                                # and drops: noticed, and waited for again
        w.remote_away._check_network()
        assert process_events(qapp, lambda: not w.remote_away.running)
        assert w.remote_away.refused and w.remctl._away_timer.isActive()
        w.cfg.api_away = False
        w.remctl.apply_remote()
        assert w.remote.running and not w.remctl._away_timer.isActive()
    finally:
        w.cfg.api_enabled = w.cfg.api_away = False
        w.remctl.apply_remote()


def test_settings_away_switch(qapp, window, monkeypatch):
    from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton

    from soundboard.features.settings.settings import SettingsDialog
    from soundboard.online.network import tailscale
    w = window
    monkeypatch.setattr(tailscale, "address", lambda: remote.HOST)
    w.cfg.api_port = 0
    d = SettingsDialog(w, "remote")
    try:
        away = next(b for b in d.findChildren(QCheckBox) if "Tailscale" in b.text())
        link = next(b for b in d.findChildren(QPushButton)
                    if b.text() == "Copy a link for another device")
        assert not away.isEnabled() and not away.isChecked() and link.isHidden()
        d.remote_on.setChecked(True)
        assert away.isEnabled() and not w.remote_away.running and link.isHidden()
        away.setChecked(True)
        assert w.cfg.api_away and w.remote_away.running and not link.isHidden()
        link.click()
        assert QApplication.clipboard().text().endswith(w.cfg.api_token)
        d.remote_on.setChecked(False)
        assert not w.remote_away.running and not away.isEnabled() and link.isHidden()
    finally:
        d.close()
        w.cfg.api_enabled = w.cfg.api_away = False
        w.remctl.apply_remote()
