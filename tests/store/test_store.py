"""Sound store (online/services/store.py) and the Store tab (features/store/storetab.py), against a
fake store: no test goes online."""
import io
import json
import sys
import re
import time
import wave

import numpy as np
import pytest
from conftest import held_open, process_events
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)

from soundboard.online.network import net
from soundboard.online.services import store
from soundboard.sounds.library import Config
from soundboard.features.store import storetab
from soundboard.ui.kit.visuals.art import ART_DIR
from soundboard.ui.rail.tabinfo import TAB_KEYS, rail_order


def _sound(i, **kw):
    d = {"id": f"{i:012x}", "name": f"Sound {i}", "ext": "wav", "size": 100, "up": 0,
         "down": 0, "author": "", "created": i, "mine": 0, "tags": ["meme"]}
    d.update(kw)
    return d


def _wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes((np.sin(np.arange(4800) / 10) * 8000).astype("<i2").tobytes())
    return buf.getvalue()


class FakeStore:
    """Stands in for store._request: answers like the server, and keeps what was asked."""

    def __init__(self, sounds):
        self.sounds = {s["id"]: s for s in sounds}
        self.calls = []
        self.fail = ""
        self.cats = []          # [(category, how many)] for /v1/categories
        self.fail_cats = False
        self.catalog: dict | None = None   # /v1/catalog's answer; None: an older store without
        self.featured = []
        self.history = []
        self.catalog_calls = 0

    def __call__(self, method, path, install="", body=None, ctype="", limit=0, timeout=0, **kw):
        if path == "/v1/featured":
            return json.dumps({"sounds": self.featured}).encode()
        if path.startswith("/v1/submissions?"):
            return json.dumps({"submissions": self.history}).encode()
        if path == "/v1/catalog":   # (asked as the tab is made: not in `calls`)
            self.catalog_calls += 1
            if self.catalog is None:
                raise store.StoreError("not found")
            return json.dumps(self.catalog).encode()
        self.calls.append((method, path, install, body))
        if self.fail:
            raise store.StoreError(self.fail)
        if path == "/v1/categories":
            if self.fail_cats:
                raise store.StoreError("down")
            return json.dumps({"categories": [{"cat": c, "n": n} for c, n in self.cats],
                               "total": sum(n for _c, n in self.cats)}).encode()
        if path.startswith("/v1/sounds?"):
            return json.dumps({"sounds": list(self.sounds.values()), "more": False}).encode()
        sid = path.split("/")[3] if path.count("/") >= 3 else ""
        if path.endswith("/file"):
            return _wav()
        if path.endswith("/vote"):
            s = self.sounds[sid]
            v = json.loads(body)["value"]
            s["up"] += (v == 1) - (s["mine"] == 1)   # this install's vote moves
            s["down"] += (v == -1) - (s["mine"] == -1)
            s["mine"] = v
            return json.dumps({"up": s["up"], "down": s["down"], "mine": v}).encode()
        if path.endswith("/report"):
            return b'{"reported": true}'
        if path in ("/v1/sounds", "/v1/links"):
            return b'{"id": "abcdefabcdef", "status": "pending"}'
        raise AssertionError(path)


@pytest.fixture
def fake(monkeypatch, app_dir):
    f = FakeStore([_sound(1, up=5, author="Onion Board"), _sound(2, down=1, mine=-1)])
    monkeypatch.setattr(store, "_request", f)
    return f


def _wait(qapp, cond, n=300):
    return process_events(qapp, cond, timeout=n / 100)


def test_parse_leaves_out_odd_entries():
    good = _sound(1)
    found, more = store.parse({"sounds": [good, {**good, "id": "zz"}, {**good, "ext": "exe"},
                                          {**good, "id": f"{3:012x}", "name": ""},
                                          {"name": "no id"}, "junk"], "more": True})
    assert [s.id for s in found] == [good["id"]] and more


def test_install_id_is_made_once():
    cfg = Config()
    a = store.install_id(cfg)
    assert len(a) == 36 and store.install_id(cfg) == a == cfg.store_id


def test_check_file(tmp_path):
    p = tmp_path / "a.wav"
    p.write_bytes(_wav())
    assert store.check_file(str(p)) == ""
    (tmp_path / "b.exe").write_bytes(b"x")
    assert store.check_file(str(tmp_path / "b.exe"))
    big = tmp_path / "big.mp3"
    big.write_bytes(b"\0" * (store.MAX_BYTES + 1))
    assert store.check_file(str(big))


def test_upload_sends_the_agreement(fake, tmp_path):
    p = tmp_path / "horn.wav"
    p.write_bytes(_wav())
    assert store.upload("id-1234567890abcdef", str(p), "Horn", "meme") == "abcdefabcdef"
    method, path, install, body = fake.calls[-1]
    assert method == "POST" and path == "/v1/sounds" and install == "id-1234567890abcdef"
    assert store.AGREEMENT.encode() in body and b"Horn" in body
    # the file's own name stays on this PC
    mine = tmp_path / "My Name mic take.wav"
    mine.write_bytes(_wav() + b"x")
    store.upload("id-1234567890abcdef", str(mine), "Horn 2")
    body = fake.calls[-1][3]
    assert b'filename="sound.wav"' in body and b"My" not in body.replace(b"Horn", b"")


def test_rail_shows_store_before_setup():
    # older configs' saved tab numbers still fit: new tabs only ever go at the end
    assert TAB_KEYS[6:] == ("store", "pocket", "autoplay", "upnext")
    assert rail_order([]) == ["sounds", "upnext", "radio", "apps", "autoplay", "triggers", "voice",
                              "store", "pocket", "setup"]
    dragged = ["voice", "sounds", "setup", "radio", "apps", "triggers"]
    assert rail_order(dragged) == ["voice", "sounds", "upnext", "store", "pocket", "setup",
                                   "radio", "apps", "autoplay", "triggers"]
    # an order saved by 2.3.0 / 2.3.1, with the Chat tab that's gone now
    assert "chat" not in rail_order([*dragged[:2], "store", "chat", *dragged[2:]])
    assert rail_order([*dragged, "store", "gone"])[-1] == "store"   # dragged last: kept


def _tab(qapp, added, played):
    """`played`: what went to the player, (key, now); `t.states`: the player's state of
    a key (link_state)."""
    states: dict[str, str] = {}
    t = storetab.StoreTab(Config(), added.append, lambda data, gain: True, lambda: None,
                          link_state=lambda key: states.get(key, ""),
                          play_file=lambda data, gain, name, key, now:
                          played.append((key, now)) or True)
    t.states = states
    t.resize(800, 600)
    t.show()
    return t


def test_tab_lists_votes_and_adds(qapp, fake):
    added, played = [], []
    t = _tab(qapp, added, played)
    assert _wait(qapp, lambda: len(t._rows) == 2)
    assert all(c[2] for c in fake.calls)   # the install id goes with every call
    a, b = t._rows
    assert a.btn_up.text() == "5" and b.btn_down.isChecked()
    assert a.meta.full.startswith("by Onion Board")
    a.btn_up.click()   # shown at once...
    assert a.btn_up.isChecked() and a.btn_up.text() == "6"
    assert _wait(qapp, lambda: ("000000000001", "vote") not in t._busy)
    assert a.btn_up.text() == "6"   # ...and the store's own count agrees
    b.btn_down.click()   # the same thumb again takes the vote back
    assert _wait(qapp, lambda: ("000000000002", "vote") not in t._busy)
    assert not b.btn_down.isChecked()
    a.btn_add.click()
    assert _wait(qapp, lambda: added)
    assert added[0].endswith("Sound 1.wav")
    a.btn_play.click()   # an upload plays in the player, as a pad does
    assert a.btn_play.isChecked()   # (loading)
    assert _wait(qapp, lambda: played == [("community:000000000001", True)])
    assert ("000000000001", "now") not in t._busy
    t.states["community:000000000001"] = "playing"
    assert _wait(qapp, lambda: a.btn_play.accessibleName() == "Pause"
                 and a.btn_stop.isVisibleTo(a))
    t.hide()   # another tab: it plays on
    assert played == [("community:000000000001", True)]
    t.shutdown()


def test_an_upload_card_pauses_stops_and_queues_as_a_link_does(qapp, fake):
    """An upload's card has the link's Play next and Stop, and its Pause / Stop go to
    the player by its key."""
    links, played = [], []
    states: dict[str, str] = {}
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None,
                          link=lambda key, name, kind: links.append((key, kind)),
                          link_state=lambda key: states.get(key, ""),
                          play_file=lambda d, g, name, key, now: played.append((key, now)))
    t.resize(560, 700)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 2)
    r = t._rows[0]
    key = "community:000000000001"
    assert r.btn_queue.isVisibleTo(r) and r.btn_play.toolTip() == "Play it now"
    r.btn_queue.click()
    assert _wait(qapp, lambda: played == [(key, False)])
    states[key] = "playing"
    assert _wait(qapp, lambda: r.btn_stop.isVisibleTo(r))
    r.btn_play.click()
    assert links[-1] == (key, "pause")
    r.btn_stop.click()
    assert links[-1] == (key, "stop")
    t.shutdown()


def test_a_failed_list_says_why_and_retries(qapp, fake):
    fake.fail = "The sound store had a problem. Try again in a bit."
    t = _tab(qapp, [], [])
    assert _wait(qapp, lambda: t.stack.currentWidget() is t.oops_page
                 and t.oops.btn_retry.isVisibleTo(t))
    assert fake.fail in t.oops.line.text() and t.failed
    fake.fail = ""
    t.oops.btn_retry.click()
    assert _wait(qapp, lambda: len(t._rows) == 2)
    t.shutdown()


def test_store_down_shows_the_sad_bun_card_then_the_list(qapp, fake, monkeypatch):
    # the server answers with an error of its own: the store's down, not the user's fault
    down = store.StoreDown()
    plain = store._request

    def broken(method, path, *a, **kw):
        if path.startswith("/v1/sounds?"):
            raise down
        return plain(method, path, *a, **kw)
    monkeypatch.setattr(store, "_request", broken)
    t = _tab(qapp, [], [])
    assert _wait(qapp, lambda: t.stack.currentWidget() is t.oops_page
                 and t.oops.btn_retry.isVisibleTo(t))
    assert t.failed and t.oops.title.text() == storetab._("Sorry, the store's down")
    assert "working on" in t.oops.line.text() and t.oops.property("tone") == "error"
    assert t.oops.bun.isVisibleTo(t) and t.oops.bun.sulk
    # nothing the user can fix: no "close Onion Board and open it again", no Report
    assert not t.oops.btn_report.isVisibleTo(t) and not t.oops.what.isVisibleTo(t)
    t.resize(800, 260)                # no room for him: the words stay
    assert _wait(qapp, lambda: not t.oops.bun.isVisibleTo(t))
    assert t.oops.title.isVisibleTo(t)
    t.resize(800, 600)
    assert _wait(qapp, lambda: t.oops.bun.isVisibleTo(t))
    monkeypatch.setattr(store, "_request", plain)
    t.oops.btn_retry.click()
    assert _wait(qapp, lambda: len(t._rows) == 2)
    assert not t.failed and t.stack.currentWidget() is not t.oops_page
    assert t.bun.isVisibleTo(t)
    t.shutdown()


def test_server_errors_mean_the_store_is_down(monkeypatch):
    import urllib.error

    def answer(code, err):
        def urlopen(req, timeout=0, feature=""):
            raise urllib.error.HTTPError("u", code, "x", {},
                                         io.BytesIO(json.dumps({"error": err}).encode()))
        monkeypatch.setattr(net, "urlopen", urlopen)
        with pytest.raises(store.StoreError) as e:
            store._request("GET", "/v1/sounds")
        return e.value
    assert isinstance(answer(500, "server"), store.StoreDown)
    assert isinstance(answer(502, ""), store.StoreDown)
    assert not isinstance(answer(503, "queue full"), store.StoreDown)   # its own message
    assert not isinstance(answer(404, "not found"), store.StoreDown)
    assert answer(500, "server").back == 0


def test_the_free_plans_limit_used_up_is_maintenance_with_how_long(monkeypatch):
    import urllib.error

    def urlopen(req, timeout=0, feature=""):
        raise urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(
            json.dumps({"error": "maintenance", "in": 5 * 3600 + 600}).encode()))
    monkeypatch.setattr(net, "urlopen", urlopen)
    with pytest.raises(store.StoreDown) as e:
        store._request("GET", "/v1/sounds")
    assert store.is_down() and e.value.back > 0
    title, line = store.down_words(e.value.back)
    assert title == "The store's down for maintenance"
    assert line == "It'll be back in about 5 hours."
    assert str(e.value) == f"{title}. {line}"
    assert store.down_words(store.time.time() + 600)[1] == "It'll be back in under an hour."
    assert store.down_words(0)[0] == "Sorry, the store's down"


def test_maintenance_card_says_how_long_and_nothing_to_fix(qapp, fake, monkeypatch):
    plain = store._request
    back = store.time.time() + 3 * 3600

    def broken(method, path, *a, **kw):
        if path.startswith("/v1/sounds?"):
            raise store.StoreDown(back)
        return plain(method, path, *a, **kw)
    monkeypatch.setattr(store, "_request", broken)
    t = _tab(qapp, [], [])
    assert _wait(qapp, lambda: t.stack.currentWidget() is t.oops_page
                 and t.oops.btn_retry.isVisibleTo(t))
    assert t.oops.title.text() == "The store's down for maintenance"
    assert "about 3 hours" in t.oops.line.text()
    assert not t.oops.btn_report.isVisibleTo(t) and not t.oops.what.isVisibleTo(t)
    t.shutdown()


@pytest.fixture(autouse=True)
def _store_up():
    store._failing.clear()   # (a 500 in one test would grey Share out in the next)
    yield
    store._failing.clear()


def test_a_500_turns_sharing_off_until_that_call_works(monkeypatch):
    import urllib.error
    ok = {"/v1/categories": False}

    class Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def urlopen(req, timeout=0, feature=""):
        path = req.full_url.removeprefix(store.BASE).split("?")[0]
        if not ok.get(path, True):
            raise urllib.error.HTTPError("u", 500, "x", {}, io.BytesIO(b'{"error": "server"}'))
        return Answer(b'{"sounds": [], "more": false}')
    monkeypatch.setattr(net, "urlopen", urlopen)
    assert not store.is_down()
    with pytest.raises(store.StoreDown):
        store._request("GET", "/v1/categories")
    assert store.is_down()
    store._request("GET", "/v1/sounds?sort=top")   # another call working isn't enough
    assert store.is_down()
    ok["/v1/categories"] = True
    store._request("GET", "/v1/categories")
    assert not store.is_down()


def test_share_is_greyed_out_while_the_store_is_down(qapp, fake, monkeypatch):
    plain = store._request

    def broken(method, path, *a, **kw):
        if path == "/v1/categories":
            store._failing.add(path)
            raise store.StoreDown()
        return plain(method, path, *a, **kw)
    monkeypatch.setattr(store, "_request", broken)
    t = _tab(qapp, [], [])
    assert _wait(qapp, lambda: len(t._rows) == 2 and not t.btn_share.isEnabled())
    assert t.btn_share.toolTip() == store.down_share()
    opened = []
    monkeypatch.setattr(storetab, "ShareDialog", lambda *a, **k: opened.append(a))
    t.share("https://youtu.be/xyz", "Bruh")   # a pad's "Share to the store…" too
    assert not opened

    def fixed(*a, **k):
        store._failing.clear()   # (the categories answer again)
        return plain(*a, **k)
    monkeypatch.setattr(store, "_request", fixed)
    t.reload(fresh=True)
    assert _wait(qapp, lambda: t.btn_share.isEnabled())
    assert t.btn_share.toolTip() == ""
    t.shutdown()


def test_bun_kicks_back_then_out_then_rests():
    from soundboard.ui.bun.alive.bunnywidget import SULK_EVERY, sulk_kick
    ks = [sulk_kick(SULK_EVERY * i / 100)[0] for i in range(100)]
    assert min(ks) < -0.5 and max(ks) > 0.95 and ks[-1] == 0.0
    assert ks.index(min(ks)) < ks.index(max(ks))   # draws back, then kicks


def test_switched_off_contacts_nobody(qapp, fake, monkeypatch):
    monkeypatch.setattr(net, "allowed", lambda f: f != store.FEATURE)
    t = _tab(qapp, [], [])
    assert _wait(qapp, lambda: t.message.isVisibleTo(t))
    assert not fake.calls and "off" in t.msg_title.text().lower()
    t.shutdown()


def test_switched_off_while_loading_keeps_saying_off(qapp, fake, monkeypatch):
    # the list still on its way when the store is switched off: its late refusal
    # mustn't replace "The store is off" (and its way to Settings) with "Couldn't open"
    import threading
    go, asked = threading.Event(), threading.Event()
    plain = store._request

    def slow(method, path, *a, **kw):
        if path.startswith("/v1/sounds?"):
            asked.set()
            go.wait(5)
            raise store.StoreError("The sound store is switched off.")
        return plain(method, path, *a, **kw)
    monkeypatch.setattr(store, "_request", slow)
    t = _tab(qapp, [], [])
    assert _wait(qapp, asked.is_set)
    monkeypatch.setattr(net, "allowed", lambda f: f != store.FEATURE)
    t.reload()
    assert "off" in t.msg_title.text().lower()
    go.set()
    _wait(qapp, lambda: False, n=30)
    assert t.msg_title.text() == storetab._("The store is off") and t.msg_btn.isVisibleTo(t)
    t.shutdown()


def test_switched_off_in_settings_while_loading_says_off(qapp, fake, monkeypatch):
    # the switch in Settings > Privacy while the list is on its way, with no reload: the
    # cut connection's late failure said "Couldn't open the store" over "The store is off"
    import threading
    go, asked = threading.Event(), threading.Event()
    plain = store._request

    def slow(method, path, *a, **kw):
        if path.startswith("/v1/sounds?"):
            asked.set()
            go.wait(5)
            raise store.StoreError("Couldn't reach the sound store. Check your internet.")
        return plain(method, path, *a, **kw)
    monkeypatch.setattr(store, "_request", slow)
    t = _tab(qapp, [], [])
    assert _wait(qapp, asked.is_set)
    net.configure_features(off=[store.FEATURE])
    go.set()
    _wait(qapp, lambda: False, n=30)
    assert t.msg_title.text() == storetab._("The store is off") and t.msg_btn.isVisibleTo(t)
    monkeypatch.setattr(store, "_request", plain)
    net.configure_features()   # back on: the list comes again
    assert _wait(qapp, lambda: len(t._rows) == 2)
    t.shutdown()


def test_a_late_answer_after_shutdown_is_dropped(qapp, fake):
    t = _tab(qapp, [], [])
    t.shutdown()
    _wait(qapp, lambda: False, n=20)
    assert not t._rows


def test_covers_go_up_to_fifty():
    assert [store.cover_id(v) for v in (1, 40, 41, 50, 51, 0, "5", True)] == [
        1, 40, 41, 50, 0, 0, 0, 0,
    ]
    assert all((ART_DIR / f"store-{i}.png").is_file() for i in range(1, store.COVERS + 1))


def test_share_cover_grid_and_footer_fit_a_short_window(qapp):
    from PySide6.QtWidgets import QWidget

    parent = QWidget()
    parent.resize(800, 520)
    parent.show()
    d = storetab.ShareDialog("id-1234567890abcdef", parent)
    d.show()
    scroll = d.frame.body_scroll
    assert scroll is not None
    covers = [d.covers.button(i) for i in range(1, 51)]
    assert len({b.y() for b in covers}) == 5
    assert len({b.x() for b in covers}) == 10
    first, last = covers[0], covers[-1]
    assert abs(first.x() - (d.tags.geometry().right() - last.geometry().right())) <= 1
    bar = scroll.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum())
    assert scroll.viewport().rect().contains(last.mapTo(
        scroll.viewport(), last.rect().bottomRight()))
    assert d.btn_send.isVisibleTo(d) and not scroll.isAncestorOf(d.btn_send)
    d.close()
    parent.close()


@pytest.mark.parametrize("height", [520, 940])
@pytest.mark.parametrize("link", ["", "https://youtu.be/xyz", "invalid"])
def test_share_switch_keeps_common_controls_in_place(qapp, height, link):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QWidget

    parent = QWidget()
    parent.resize(1200, height)
    parent.show()
    d = storetab.ShareDialog("id-1234567890abcdef", parent, link)
    d.show()

    def positions():
        QTest.qWait(20)
        controls = (*d.mode_btns.values(), d.name, d.category, d.covers.button(1),
                    d.covers.button(50), d.tags, d.btn_send, d.btn_cancel)
        return d.geometry(), [(w.mapTo(d, QPoint()), w.size()) for w in controls]

    try:
        initial = positions()
        for mode in (["file", "link"] if link else ["link", "file"]) * 2:
            QTest.mouseClick(d.mode_btns[mode], Qt.MouseButton.LeftButton)
            assert positions() == initial
            assert d.link.isVisible() == (mode == "link")
            assert d.agree.isVisible() == (mode == "file")
    finally:
        d.close()
        parent.close()


def test_share_needs_a_file_a_name_and_the_tick(qapp, fake, tmp_path):
    from soundboard.ui.kit import busy
    p = tmp_path / "my_horn.mp3"
    p.write_bytes(b"\xff\xfb\x90\x64" + bytes(413))
    d = storetab.ShareDialog("id-1234567890abcdef")
    assert busy.is_busy(d.btn_send)
    d.covers.button(50).click()
    d.category.setCurrentIndex(d.category.findData("games"))
    d.set_file(str(p))
    assert d.name.text() == "my horn" and busy.is_busy(d.btn_send)
    d.name.setText("Custom horn name")
    d.agree.setChecked(True)
    assert not busy.is_busy(d.btn_send)
    d.btn_send.click()
    assert _wait(qapp, lambda: d.sent)
    assert fake.calls[-1][1] == "/v1/sounds"
    assert b'name="cat"\r\n\r\ngames' in fake.calls[-1][3]
    assert b'name="cover"\r\n\r\n50' in fake.calls[-1][3]
    assert b'name="name"\r\n\r\nCustom horn name' in fake.calls[-1][3]
    d.close()


@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


def test_store_tab_in_the_window(window, qapp, tmp_path):
    from soundboard.ui.rail.tabinfo import TAB_INDEX
    i = TAB_INDEX["store"]
    assert isinstance(window.store, storetab.StoreTab) and window.tabs.isTabVisible(i)
    order = [b.index for b in window.rail.buttons]
    # before Setup, with only Pocket between
    assert order.index(i) == order.index(TAB_INDEX["setup"]) - 2
    assert order.index(TAB_INDEX["pocket"]) == order.index(TAB_INDEX["setup"]) - 1
    window.tabctl.set_tab_on("store", False)
    assert not isinstance(window.store, storetab.StoreTab)
    window.tabctl.set_tab_on("store", True)
    window.tabctl.load_tab("store")   # (made when it's first opened)
    assert isinstance(window.store, storetab.StoreTab)
    # the tab's "Add" goes through the window's own importer (a file dropped on it)
    f = tmp_path / "Store horn.wav"
    f.write_bytes(_wav())
    n = len(window.cfg.sounds)
    window.store._add_file(str(f))
    assert process_events(qapp, lambda: len(window.cfg.sounds) == n + 1, timeout=15)
    assert window.cfg.sounds[-1].name == "Store horn"


def _chip_name(window) -> str:
    from PySide6.QtWidgets import QPushButton

    from soundboard.sounds.linkids import PLAY_ID
    chip = window._chips.get(PLAY_ID)
    return chip.findChild(QPushButton, "chipname").text() if chip is not None else ""


def test_community_play_plays_as_a_pad_in_the_window(window, qapp, monkeypatch):
    """An upload's Play in the real window: the pad playing stops (as a pad's press
    stops it), the player bar and its Now playing chip show the sound, and another
    Play swaps it, chip and all."""
    from engine.playback.engine import SR
    from soundboard.sounds.linkids import PLAY_ID
    from soundboard.ui.rail.tabinfo import TAB_INDEX
    from test_space_and_playing import FakePlayer
    monkeypatch.setattr(store, "_request", FakeStore([_sound(1, name="Air horn"),
                                                      _sound(2, name="Gasp")]))
    player = FakePlayer(window, monkeypatch)
    plain = window.engine.play

    def play(sid, *a, **k):   # (solo: the other pads stop, as the engine does)
        if k.get("mode") == "solo":
            for s in [s for s in player.voices if s != sid and not s.startswith("__")]:
                player.voices.pop(s)
        return plain(sid, *a, **k)
    monkeypatch.setattr(window.engine, "play", play)
    sid = window.cfg.sounds[0].id
    window.audio[sid] = np.zeros((SR * 5, 2), dtype=np.float32)
    window.playctl.play(sid)
    assert sid in player.voices
    window.show()
    window.tabs.setCurrentIndex(TAB_INDEX["store"])
    t = window.store
    assert process_events(qapp, lambda: len(t._rows) == 2, timeout=10)
    a, b = t._rows
    a.btn_play.click()
    assert process_events(qapp, lambda: PLAY_ID in player.voices, timeout=10)
    assert sid not in player.voices and window.meta(PLAY_ID).name == "Air horn"
    assert process_events(qapp, lambda: window.transport.isVisible()
                          and a.btn_play.accessibleName() == "Pause", timeout=5)
    assert process_events(qapp, lambda: _chip_name(window).startswith("Air horn"), timeout=5)
    b.btn_play.click()
    assert process_events(qapp, lambda: window.meta(PLAY_ID).name == "Gasp", timeout=10)
    assert process_events(qapp, lambda: _chip_name(window).startswith("Gasp")
                          and a.btn_play.accessibleName() == "Play", timeout=5)


def test_links_parse_only_known_sites():
    ok = _sound(7, ext="link", link="https://youtube.com/watch?v=abc")
    bad = [_sound(8, ext="link", link="https://evil.example.com/a.mp3"),
           _sound(9, ext="link", link="http://youtube.com/watch?v=abc"),
           _sound(10, ext="link", link="")]
    found, _more = store.parse({"sounds": [ok, *bad]})
    assert [s.id for s in found] == [ok["id"]] and found[0].is_link
    assert storetab.meta_line(found[0]).startswith("YouTube link")


def test_share_link_sends_only_the_link(fake):
    fake_ok = b'{"id": "abcdefabcdef", "status": "pending"}'
    calls = []

    def answer(method, path, install="", body=None, *a, **k):
        calls.append((path, json.loads(body)))
        return fake_ok
    store._request = answer   # (fake's monkeypatch puts it back)
    assert store.share_link("id-1234567890abcdef", "https://youtu.be/xyz", "Clip") == \
        "abcdefabcdef"
    path, sent = calls[-1]
    assert path == "/v1/links" and sent["agree"] == store.LINK_AGREEMENT
    assert sent["link"] == "https://youtu.be/xyz" and "file" not in sent
    with pytest.raises(store.StoreError):
        store.share_link("id-1234567890abcdef", "https://example.com/x", "x")


def test_a_link_row_goes_through_the_link_downloader(qapp, fake):
    fake.sounds = {f"{7:012x}": _sound(7, ext="link", link="https://youtube.com/watch?v=abc",
                                       name="Clip")}
    links = []
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None,
                          link=lambda url, name, kind: links.append((url, name, kind)))
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 1)
    r = t._rows[0]
    r.btn_play.click()
    r.btn_add.click()
    assert links == [("https://youtube.com/watch?v=abc", "Clip", "now"),
                     ("https://youtube.com/watch?v=abc", "Clip", "add")]
    assert not r.btn_play.isChecked()   # (nothing plays in the tab itself)
    assert not any(c[1].endswith("/file") for c in fake.calls)
    t.shutdown()


def test_share_window_on_a_link(qapp, fake):
    from soundboard.ui.kit import busy
    d = storetab.ShareDialog("id-1234567890abcdef", None, "https://youtu.be/xyz", "Bruh")
    assert d.mode == "link" and d.name.text() == "Bruh" and not d.agree.isVisibleTo(d)
    assert not busy.is_busy(d.btn_send)   # a link needs no tick
    d.link.setText("https://example.com/not-a-video")
    assert busy.is_busy(d.btn_send)
    d.link.setText("https://youtu.be/xyz")
    d.name.setText("Custom link name")
    d.covers.button(49).click()
    d.btn_send.click()
    assert _wait(qapp, lambda: d.sent)
    assert fake.calls[-1][1] == "/v1/links"
    submitted = json.loads(fake.calls[-1][3])
    assert submitted["cover"] == 49
    assert submitted["name"] == "Custom link name"
    d.close()


def test_card_tooltips_never_read_html(qapp):
    from soundboard.features.sounds.youtube.ytsearch import ClampLabel, plain_tip
    lbl = ClampLabel('<img src="x"><b>Loud</b> & proud')
    assert lbl.toolTip() == plain_tip('<img src="x"><b>Loud</b> & proud')
    assert "<img" not in lbl.toolTip() and "&lt;img" in lbl.toolTip()
    lbl.set_full("a", "<b>b</b>")
    assert lbl.toolTip() == "<p>&lt;b&gt;b&lt;/b&gt;</p>"
    assert plain_tip("") == ""


def test_categories_filter_the_list(qapp, fake):
    fake.cats = [("games", 3), ("memes", 1)]
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.show()
    pick = t.cat_pick
    assert _wait(qapp, lambda: len(t._rows) == 2 and pick.count() == 3)
    assert [pick.itemText(i) for i in range(3)] == ["All categories", "Games (3)", "Memes (1)"]
    assert t.sort_pick.currentData() == "trending"
    assert pick.currentIndex() == 0
    # it opens on Trending: what's popular right now
    assert "sort=trending" in next(c[1] for c in fake.calls if c[1].startswith("/v1/sounds"))
    pick.activated.emit(pick.findData("games"))
    assert _wait(qapp, lambda: "cat=games" in fake.calls[-1][1])
    assert pick.currentData() == "games"
    # the order and the words keep the category
    t.set_sort("new")
    assert _wait(qapp, lambda: "sort=new" in fake.calls[-1][1]
                 and "cat=games" in fake.calls[-1][1])
    assert sum(c[1] == "/v1/categories" for c in fake.calls) == 1   # asked once
    # an empty category: a way back to All
    fake.sounds = {}
    t.set_cat("memes")
    assert _wait(qapp, lambda: t.msg_btn.isVisibleTo(t) and t.msg_btn.text() == "All")
    t.msg_btn.click()
    assert _wait(qapp, lambda: "cat=" not in fake.calls[-1][1])
    # every sound, newest first: the box says Newest
    assert t.sort_pick.currentData() == "new"
    # Trending was had when the tab opened: shown again as it was, the store not asked
    asked = len(fake.calls)
    t.sort_pick.activated.emit(t.sort_pick.findData("trending"))
    assert _wait(qapp, lambda: len(t._rows) == 2)
    assert len(fake.calls) == asked and t.sort_pick.currentData() == "trending"
    # Most liked: every sound by votes, not had yet
    t.sort_pick.activated.emit(t.sort_pick.findData("top"))
    assert _wait(qapp, lambda: "sort=top" in fake.calls[-1][1] and "cat=" not in fake.calls[-1][1])
    # Refresh asks for the list and the categories again
    asked = len(fake.calls)
    t.btn_reload.click()
    assert _wait(qapp, lambda: sum(c[1] == "/v1/categories" for c in fake.calls) == 2
                 and any("sort=top" in c[1] for c in fake.calls[asked:]))
    t.shutdown()


def test_the_list_is_not_a_tab_stop(qapp, fake):
    """Tab went to the list itself first: a stop with no name a screen reader could say."""
    from PySide6.QtCore import Qt
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.show()
    assert _wait(qapp, lambda: t._rows)
    assert t.list_area.focusPolicy() == Qt.FocusPolicy.NoFocus
    t.shutdown()


def test_switched_back_on_the_store_says_so(qapp, fake):
    """Community off and on again in Privacy: the list just reloaded, no word why."""
    from conftest import said
    from soundboard.online.network import net
    from soundboard.online.services import store
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.show()
    assert _wait(qapp, lambda: t._rows)
    try:
        net.configure_features([store.FEATURE])
        t._follow_switch()
        assert t._off
        net.configure_features()
        t._follow_switch()
        assert "on again" in said(t)
    finally:
        net.configure_features()
        t.shutdown()


def test_a_closed_tab_leaves_no_widget_behind(qapp, fake):
    """A card's button outside its layout had no parent: nothing deleted it, and its click
    kept the closed tab, with every card, in memory (one more tab each visit)."""
    import shiboken6
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QPushButton
    fake.featured = [_sound(3, cover=8)]
    before = [w for w in qapp.allWidgets() if w.parentWidget() is None]
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 2 and t.highlights.isVisible())
    card = t.highlights.rows[0]
    assert card.where.isHidden() and card.btn_queue.isHidden()   # (no room for them there)
    loose = [w for w in qapp.allWidgets()
             if w.parentWidget() is None and w is not t and w not in before]
    assert not [w for w in loose if isinstance(w, QPushButton) or w.objectName() == "hint"]
    t.shutdown()
    t.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not shiboken6.isValid(card.btn_queue) and not shiboken6.isValid(card.where)


def test_community_uploads_lists_the_stores_own_sounds(qapp, fake):
    fake.cats = [("onionboard", 2), ("games", 3)]
    fake.featured = [_sound(3, cover=8)]
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.show()
    pick = t.cat_pick
    assert _wait(qapp, lambda: len(t._rows) == 2 and t.highlights.isVisible())
    assert t.highlights.rows[0].sound.cover == 8
    assert pick.count() == 2 and pick.itemText(1) == "Games (3)"
    t.highlights.all.click()
    assert _wait(qapp, lambda: "source=members" in fake.calls[-1][1])
    # (it stays over every list, so the cards under it never jump)
    assert t.highlights.isVisible()
    t.set_cat("games")
    t.set_sort("new")
    t.sources["links"].click()
    assert _wait(qapp, lambda: all(q in fake.calls[-1][1]
                                   for q in ("cat=games", "sort=new", "source=links")))
    t.shutdown()


def test_member_highlight_votes_stay_in_sync_with_the_grid(qapp, fake):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    sid = "000000000002"
    fake.sounds[sid].update(up=4, down=0, mine=1)
    fake.featured = [{**fake.sounds[sid], "mine": 0}]
    store.keep_vote(sid, 4, 0, 1)
    t = _tab(qapp, [], [])
    try:
        assert _wait(qapp, lambda: len(t._rows) == 2 and t.highlights.rows)
        grid = t._rows[1]

        def check(up, down, mine):
            for row in (t.highlights.rows[0], grid):
                assert (row.btn_up.text(), row.btn_down.text()) == (str(up), str(down))
                assert (row.btn_up.isChecked(), row.btn_down.isChecked()) == (mine == 1, mine == -1)

        def click(button):
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            assert _wait(qapp, lambda: (sid, "vote") not in t._busy)

        check(4, 0, 1)
        for down in (1, 0, 1, 0):
            click(t.highlights.rows[0].btn_down)
            check(3, down, -down)

        old = t.highlights.rows[0]
        t._update_highlights(fresh=True)
        assert _wait(qapp, lambda: t.highlights.rows[0] is not old)
        check(3, 0, 0)
        click(grid.btn_up)
        check(4, 0, 1)
    finally:
        t.shutdown()


def test_member_history(qapp, fake):
    from soundboard.features.store.members import Submissions
    fake.history = [_sound(i, status=k, cover=2) for i, k in
                    enumerate(("live", "pending", "rejected"))]
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.show()
    t.history.click()
    dlg = t.findChild(Submissions)
    assert _wait(qapp, lambda: dlg.offset == 3)
    from PySide6.QtWidgets import QLabel
    states = {w.text() for w in dlg.findChildren(QLabel, "pill")}
    assert states == {"Approved", "Pending", "Rejected"}
    dlg.close()
    t.shutdown()


def test_no_categories_only_all(qapp, fake):
    fake.fail_cats = True
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 2)
    qapp.processEvents()
    assert t.cat_pick.count() == 1 and t.sort_pick.currentData() == "trending"
    t.shutdown()


def test_sound_grid_fills_the_tab(qapp, fake):
    fake.sounds = {f"{i:012x}": _sound(i, cat="games", created=int(time.time()) - 3 * 86400)
                   for i in range(1, 7)}
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.resize(1800, 700)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 6 and t.stack.currentWidget() is t.list_area)
    process_events(qapp, lambda: False, timeout=0.3)
    assert len({r.x() for r in t._rows}) == 5 and len({r.y() for r in t._rows}) == 2
    assert t._rows[4].geometry().right() > 1600
    t.resize(1150, 700)
    process_events(qapp, lambda: False, timeout=0.3)
    a, b = t._rows[:2]
    assert a.where.text() == "Games · 3 days ago"
    assert a.x() < b.x() and b.y() == a.y()
    assert a.btn_add.text()
    # every width down to the smallest window's tab: a line never wider than the list,
    # Add's word going (its picture stays) before Report would be cut off
    for width in range(1900, 419, -20):
        t.resize(width, 700)
        process_events(qapp, lambda: False, timeout=0.05)
        room = t.list_area.viewport().width() - storetab.LIST_GAP
        for r in t._rows:
            assert r.geometry().right() < room, width
            assert r.btn_report.mapTo(r, r.btn_report.rect().topRight()).x() < r.width(), width
    t.shutdown()


def test_cards_fit_by_the_widest_card_not_the_first(qapp, fake):
    # the first card a plain file (no Play next) with a short second line; the rest links
    # with a longer one, one playing (Pause and Stop): none past the list's edge, and
    # LIST_GAP left between the cards and the scroll bar
    url = "https://www.myinstants.com/en/instant/bruh/"
    fake.sounds = {f"{1:012x}": _sound(1, cat="games", created=int(time.time()) - 86400)}
    for i in range(2, 30):
        fake.sounds[f"{i:012x}"] = _sound(i, ext="link", link=url if i == 2 else f"{url}{i}/",
                                          cat="reactions",
                                          created=int(time.time()) - 33 * 86400)
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None,
                          link=lambda u, name, kind: None,
                          link_state=lambda u: "playing" if u == url else "")
    t.resize(1900, 700)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 29 and t.stack.currentWidget() is t.list_area)
    assert _wait(qapp, lambda: t._rows[1].btn_stop.isVisibleTo(t._rows[1]))
    for width in range(1900, 419, -15):
        t.resize(width, 700)
        process_events(qapp, lambda: False, timeout=0.05)
        room = t.list_area.viewport().width() - storetab.LIST_GAP
        for r in t._rows:
            assert r.geometry().right() < room, width
            assert r.btn_report.mapTo(r, r.btn_report.rect().topRight()).x() < r.width(), width
    t.shutdown()


def test_playing_a_link_never_moves_the_cards(qapp, fake):
    # Pause and Stop coming out on one card: no column grows, no card moves
    url = "https://www.myinstants.com/en/instant/bruh/"
    fake.sounds = {f"{i:012x}": _sound(i, ext="link", link=f"{url}{i}/", cat="reactions",
                                       name="Michael Jackson Hee Hee" if i == 11 else f"S{i}",
                                       created=int(time.time()) - 33 * 86400)
                   for i in range(1, 25)}
    state = {"now": ""}
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None,
                          link=lambda u, name, kind: None,
                          link_state=lambda u: state["now"] if u == f"{url}11/" else "")
    t.resize(1900, 700)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 24 and t.stack.currentWidget() is t.list_area)
    r = t._rows[10]
    for width in (1900, 1600, 1250, 900, 640, 440):
        t.resize(width, 700)
        state["now"] = ""
        assert _wait(qapp, lambda: not r.btn_stop.isVisibleTo(r))
        process_events(qapp, lambda: False, timeout=0.1)
        before = [c.geometry() for c in t._rows]
        state["now"] = "playing"
        assert _wait(qapp, lambda: r.btn_stop.isVisibleTo(r))
        process_events(qapp, lambda: False, timeout=0.1)
        assert [c.geometry() for c in t._rows] == before, width
    t.shutdown()


def test_a_link_card_plays_now_pauses_stops_and_queues(qapp, fake):
    """Play plays a link now (over one that's playing), then turns Pause, Resume while
    it's paused, with Stop beside it; Play next waits for what's playing. The card follows
    the player, which the bottom strip stops and pauses too."""
    url = "https://www.myinstants.com/en/instant/bruh/"
    fake.sounds = {f"{9:012x}": _sound(9, ext="link", link=url, name="BRUH")}
    links, state = [], {"now": ""}
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None,
                          link=lambda u, name, kind: links.append(kind),
                          link_state=lambda u: state["now"] if u == url else "")
    t.resize(560, 700)   # (one card a row, room for its buttons' words)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 1)
    r = t._rows[0]
    assert r.btn_queue.isVisibleTo(r) and not r.btn_stop.isVisibleTo(r)
    r.btn_play.click()
    assert links == ["now"] and not r.btn_play.isChecked()
    state["now"] = "loading"
    assert _wait(qapp, lambda: r.btn_play.isChecked())
    r.btn_play.click()   # (still downloading: nothing more)
    assert links == ["now"]
    state["now"] = "playing"
    assert _wait(qapp, lambda: r.btn_stop.isVisibleTo(r))
    assert r.btn_play.accessibleName() == "Pause"
    r.btn_play.click()
    assert links[-1] == "pause"
    state["now"] = "paused"
    assert _wait(qapp, lambda: r.btn_play.accessibleName() == "Resume")
    r.btn_stop.click()
    assert links[-1] == "stop"
    state["now"] = ""   # (stopped, or ended)
    assert _wait(qapp, lambda: not r.btn_stop.isVisibleTo(r))
    assert r.btn_play.accessibleName() == "Play" and not r.btn_play.isChecked()
    r.btn_queue.click()
    assert links[-1] == "play"
    t.shutdown()


def test_rows_keep_clear_of_the_scroll_bar(qapp, fake):
    from uicheck import assert_breathing_room
    fake.sounds = {f"{i:012x}": _sound(i) for i in range(1, 21)}   # enough to scroll
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    for width in (800, 620, 420):
        t.resize(width, 500)
        t.show()
        assert _wait(qapp, lambda: len(t._rows) == 20)
        process_events(qapp, lambda: False, timeout=0.2)
        assert t.list_area.verticalScrollBar().isVisible()
        assert_breathing_room(t.list_area, edge=0)   # 8 px between every row and the bar
    t.shutdown()


def test_a_sound_from_myinstants_is_voted_on_and_comes_from_the_site(qapp, fake):
    fake.sounds = {f"{8:012x}": _sound(8, ext="link", name="Vine boom", up=3, tags=["memes"],
                                       link="https://myinstants.com/media/sounds/vine-boom.mp3",
                                       author="Myinstants", source="myinstants", cat="memes")}
    links = []
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None,
                          link=lambda url, name, kind: links.append((url, name, kind)))
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 1)
    r = t._rows[0]
    assert r.meta.full.startswith("From Myinstants · Memes · ")   # (one line: one hint)
    assert r.btn_up.isVisibleTo(r) and r.btn_report.isVisibleTo(r)
    r.btn_up.click()
    assert _wait(qapp, lambda: any(c[1].endswith("/vote") for c in fake.calls))
    r.btn_add.click()
    assert links == [("https://myinstants.com/media/sounds/vine-boom.mp3", "Vine boom", "add")]
    assert not any(c[1].endswith("/file") for c in fake.calls)
    t.shutdown()


def test_parse_keeps_known_categories_only():
    found, _more = store.parse({"sounds": [_sound(1, cat="games", source="myinstants"),
                                           _sound(2, cat="bogus")]})
    assert [(s.cat, s.source) for s in found] == [("games", "myinstants"), ("", "")]
    assert store.cat_name("tv") == "TV" and store.cat_name("bogus") == ""


def test_a_file_that_isnt_the_sound_it_says_is_not_kept(fake, monkeypatch):
    """The server walks every file it takes; the app still keeps only what starts like the
    sound it was told about (never a program or a page saved as "x.wav")."""
    s = store.parse({"sounds": [_sound(7, name="tricky")]})[0][0]
    assert store.looks_like(_wav(), "wav") and not store.looks_like(_wav(), "mp3")
    for junk in (b"MZ\x90\x00" + bytes(100), b"<html><script>alert(1)</script></html>",
                 b"#!/bin/sh\nrm -rf ~\n" * 4, b"", b"RIFF"):
        monkeypatch.setattr(store, "_request", lambda *a, j=junk, **k: j)
        with pytest.raises(store.StoreError):
            store.fetch(s)
        assert not s.path.exists() and not s.path.with_name(s.path.name + ".part").exists()
    monkeypatch.setattr(store, "_request", fake)
    assert store.fetch(s).read_bytes() == _wav()


def test_a_store_name_never_leaves_the_store_folder_or_hides_its_type(fake):
    root = (store.library.APP_DIR / "store").resolve()
    for name in ("../../../evil", r"..\..\Startup\x", r"C:\Windows\x", "con", "a\u202e3pm.exe",
                 "x\u200b\u2066.bat", "<script>"):
        s = store.Sound(id="0123456789ab", name=name, ext="wav")
        p = s.path.resolve()
        assert p.is_relative_to(root) and p.parent.name == "0123456789ab", name
        assert p.suffix == ".wav"
        assert not re.search("[\u200b-\u200f\u202a-\u202e\u2066-\u2069<>]", p.name), name


def test_every_sound_gets_a_picture_from_its_name_tags_or_category():
    """The Store rows' tiles: a word in the name first, then the tags, then the category's
    picture, else a speaker; the same sound always gets the same colour."""
    from soundboard.features.store import storelook

    def snd(**kw):
        return store.Sound(**{"id": "000000000001", "name": "Xyz", "ext": "wav", **kw})
    assert storelook.sound_emoji(snd(name="Air horn (stadium)")) == "📢"
    assert storelook.sound_emoji(snd(name="Tavern crowd chatter")) == "🍺"
    assert storelook.sound_emoji(snd(tags=["horror"])) == "👻"
    assert storelook.sound_emoji(snd(cat="games")) == "🎮"
    assert storelook.sound_emoji(snd(name="Whatever")) == storelook.FALLBACK
    # whole words only: "Window" isn't "win", "Alright" isn't "right"
    assert storelook.sound_emoji(snd(name="Window")) == storelook.FALLBACK
    assert storelook.sound_emoji(snd(name="Alright")) == storelook.FALLBACK
    assert storelook.tile_hue(snd(id="abc")) == storelook.tile_hue(snd(id="abc"))


def test_sound_cards_keep_icon_controls_while_playing(qapp, fake):
    added, played = [], []
    t = _tab(qapp, added, played)
    assert _wait(qapp, lambda: len(t._rows) == 2)
    a, b = t._rows
    assert a.tile is None and a.line
    assert a.btn_play.text() == "" and a.btn_queue.text() == ""
    assert a.btn_play.toolTip() and a.btn_queue.toolTip()
    assert a.x() < b.x() and a.y() == b.y()
    a.btn_play.click()
    assert a.btn_play.isChecked()
    assert _wait(qapp, lambda: played)
    t.states["community:000000000001"] = "playing"
    process_events(qapp, lambda: False, timeout=0.3)
    assert a.btn_play.isChecked() and a.btn_play.text() == ""
    t.states.clear()   # (it ended)
    assert _wait(qapp, lambda: not a.btn_play.isChecked())
    t.shutdown()


def test_a_refused_name_or_tags_says_so():
    # the server refuses a link or a blocked word in a shared name or its tags
    said = store._why(422, "not allowed")
    assert "name" in said and "links" in said
    assert said != store._why(500, "")


def test_playing_a_link_keeps_the_rows_where_they_are(window, qapp, monkeypatch):
    """The download bar opening over the tabs for a played link pushed the list down: the
    row just clicked slid ~130 px away. The list scrolls by as much, so it stays put."""
    from soundboard.ui.rail.tabinfo import TAB_INDEX
    sounds = [_sound(i, ext="link", link=f"https://www.myinstants.com/en/instant/s{i}/")
              for i in range(1, 40)]
    monkeypatch.setattr(store, "_request", FakeStore(sounds))
    w = window
    w.show()
    w.resize(1400, 900)
    w.tabs.setCurrentIndex(TAB_INDEX["store"])
    st = w.store
    st.reload()
    assert _wait(qapp, lambda: len(st._rows) > 20)
    process_events(qapp, lambda: False, 0.3)
    sb = st.list_area.verticalScrollBar()
    sb.setValue(sb.maximum() // 2)
    process_events(qapp, lambda: False, 0.2)
    rows = [r for r in st._rows if r.visibleRegion().boundingRect().height() > 30]
    row = rows[len(rows) // 2]
    y = row.mapTo(w, row.rect().topLeft()).y()
    row.btn_play.click()
    assert _wait(qapp, lambda: w.download_bar.isVisible())
    process_events(qapp, lambda: False, 0.5)
    assert abs(row.mapTo(w, row.rect().topLeft()).y() - y) <= 2


def test_names_and_tags_with_links_are_caught_before_sending():
    assert store.check_words("Air horn", "meme, horn") == ""
    assert store.check_words("Mr. Bean", "e.g. funny") == ""
    for name, tags in [("get it at example.com", ""), ("horn", "www.spam"),
                       ("join discord.gg/abc", ""), ("horn", "https://x.y")]:
        assert store.check_words(name, tags), (name, tags)
    with pytest.raises(store.StoreError):
        store.share_link("i", "https://www.youtube.com/watch?v=abc", "see example.com")


def test_cards_are_made_inside_the_list(qapp, fake, monkeypatch):
    """Joining the list from outside styled every card twice: half a page's cost, and a
    window stuck for 5 s and more on a slower PC."""
    parents = []
    real = storetab.SoundRow

    def made(*a, **k):
        r = real(*a, **k)
        parents.append(r.parentWidget())
        return r

    monkeypatch.setattr(storetab, "SoundRow", made)
    t = _tab(qapp, [], [])
    assert _wait(qapp, lambda: len(t._rows) == 2)
    assert parents and all(p is t.list_area.widget() for p in parents)
    assert all(r.isVisible() for r in t._rows)
    t.close()


def test_big_counts_stay_short():
    from soundboard.features.store.storerow import COUNT_W, count_text
    for n, text in ((0, "0"), (999, "999"), (1000, "1k"), (4356, "4.4k"), (78429, "78.4k"),
                    (99949, "99.9k"), (99950, "100k"), (337040, "337k"), (999499, "999k"),
                    (999500, "1M"), (1234567, "1.2M"), (12345678, "12.3M")):
        assert count_text(n) == text
        assert len(text) <= len(COUNT_W)


def _big_list(fake, n=30):
    fake.sounds = {f"{i:012x}": _sound(i) for i in range(1, n + 1)}
    return store.parse({"sounds": list(fake.sounds.values())})[0]


def test_a_long_list_comes_a_few_cards_at_a_time_behind_the_loading_page(qapp, fake, monkeypatch):
    """Fifty cards made at once held the window for over a second on a slower PC, the first
    time the tab opened: nothing's left to the window between them."""
    monkeypatch.setattr(storetab, "CARDS_SLICE_S", 0.0)   # (one card a go)
    found = _big_list(fake)
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.resize(800, 600)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 30)   # (opened: the first list)
    t._clear()
    t._offset = 0   # (as a reload does)
    t._serial += 1
    t._on_listed(t._serial, (True, found, False, None), False, "")
    # back from the call with a card made: the loading page up, its bar on its way
    assert not t._rows and len(t._new_cards.made) == 1
    assert t.message.isVisibleTo(t) and t.msg_bar.isVisibleTo(t.message)
    assert t.msg_bar.maximum() == 30
    qapp.processEvents()
    assert t.msg_bar.value() >= 1
    assert _wait(qapp, lambda: len(t._rows) == 30)
    assert t._new_cards is None and t.stack.currentWidget() is t.list_area
    assert all(r.isVisible() for r in t._rows) and t._offset == 30
    # measured as they came: the same as measuring them all
    need = t._need
    t._need = None
    assert t._card_needs() == need
    t.shutdown()


def test_the_cards_shown_stay_until_the_next_list_is_ready(qapp, fake, monkeypatch):
    monkeypatch.setattr(storetab, "CARDS_SLICE_S", 0.0)
    found = _big_list(fake)
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.resize(800, 600)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 30)
    was = list(t._rows)
    t._serial += 1
    t._on_listed(t._serial, (True, found, False, None), False, "")
    assert t._rows == was and t.stack.currentWidget() is t.list_area
    assert not t._new_cards.made[0].isVisible()   # (hidden till they all go in)
    assert _wait(qapp, lambda: t._new_cards is None)
    assert len(t._rows) == 30 and not set(t._rows) & set(was)
    t.shutdown()


def test_a_list_being_made_gives_way_to_a_newer_one(qapp, fake, monkeypatch):
    monkeypatch.setattr(storetab, "CARDS_SLICE_S", 0.0)
    found = _big_list(fake)
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.resize(800, 600)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 30)
    t._clear()
    t._offset = 0   # (as a reload does)
    t._serial += 1
    t._on_listed(t._serial, (True, found, False, None), False, "")
    first = t._new_cards
    t._serial += 1   # (the next list asked for: the old one's next go drops its cards)
    t._make_cards(first)
    assert t._new_cards is None and first.made and not t._rows
    t._serial += 1
    t._on_listed(t._serial, (True, found[:2], False, None), False, "")   # (few: all at once)
    assert len(t._rows) == 2 and t._new_cards is None and t._offset == 2
    assert not t.msg_bar.isVisibleTo(t.message)
    t.shutdown()


def test_show_more_adds_to_the_cards_when_they_are_ready(qapp, fake, monkeypatch):
    monkeypatch.setattr(storetab, "CARDS_SLICE_S", 0.0)
    found = _big_list(fake)
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.resize(800, 600)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 30)
    was = list(t._rows)
    t._serial += 1
    t._on_listed(t._serial, (False, found, False, None), True, "")
    assert t._rows == was and t.stack.currentWidget() is t.list_area
    assert _wait(qapp, lambda: len(t._rows) == 60)
    assert t._rows[:30] == was and t._offset == 60 and t.btn_more.isVisibleTo(t)
    assert all(t._grid.indexOf(r) >= 0 for r in t._rows)
    t.shutdown()


def test_closed_while_a_list_is_being_made(qapp, fake, monkeypatch):
    monkeypatch.setattr(storetab, "CARDS_SLICE_S", 0.0)
    found = _big_list(fake)
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.resize(800, 600)
    t.show()
    assert _wait(qapp, lambda: len(t._rows) == 30)
    t._serial += 1
    t._on_listed(t._serial, (True, found, False, None), False, "")
    assert t._new_cards is not None
    t.shutdown()
    assert t._new_cards is None
    process_events(qapp, lambda: False, timeout=0.1)   # (its next go finds nothing to do)


def test_share_has_its_width_before_the_store_answers(qapp, fake):
    """Room for the longest of its texts from the start: it grew, past the row's end, when
    the first answer came."""
    t = _tab(qapp, [], [])
    assert t._share_words
    assert t.btn_share.minimumWidth() == t._share_full()
    t.shutdown()


def test_header_rows_end_on_one_line(qapp, fake):
    """Every row of the Community header ends at the same right edge, in a wide tab and
    a narrow one, with one height for its buttons; no row is wider than the tab."""
    t = _tab(qapp, [], [])
    for width, last in ((1200, (t.btn_share, t.btn_reload, t.sort_pick)),
                        (800, (t.btn_share, t.btn_reload, t.sort_pick)),
                        (540, (t.history, t.btn_share, t.btn_reload, t.sort_pick))):
        t.resize(width, 600)
        _wait(qapp, lambda: False, 0.1)
        ends = {w.mapTo(t, w.rect().topRight()).x() for w in last}
        assert len(ends) == 1 and ends.pop() < t.width(), width
        assert len({w.height() for w in (*last, t.search, t.cat_pick)}) == 1, width
    t.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses")
def test_a_stores_sound_waits_for_a_scanner(fake):
    s = store.parse({"sounds": [_sound(7, name="tricky")]})[0][0]
    s.path.parent.mkdir(parents=True, exist_ok=True)
    s.path.write_bytes(b"")
    with held_open(s.path, 0.3):
        assert store.fetch(s).stat().st_size
    with held_open(s.path):   # kept from before: nothing to fetch
        assert store.fetch(s) == s.path
    s.path.write_bytes(b"")
    with held_open(s.path), pytest.raises(PermissionError):
        store.fetch(s)
    assert not s.path.with_name(s.path.name + ".part").exists()
