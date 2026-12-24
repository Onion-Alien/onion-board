"""Remote add-ons (soundboard.addons.modules kind "remote",
soundboard.features.settings.remotehost), with a tiny add-on made for the test: found and
loaded at start-up, its card on Settings → Remote, a broken one left out of Settings,
and the lan server it gets from the host: its page with no key, the API with its key,
only its actions, wrong-key lock-out, only local peers. A real server on a free
127.0.0.1 port stands in for the PC's address on the Wi-Fi."""
import http.client
import ipaddress
import json
import threading

import pytest
from PySide6.QtWidgets import QLabel

from conftest import process_events, said
from soundboard.core.userdata import backup
from soundboard.control.api import remote
from soundboard.addons import modules
from soundboard.features.settings.settings import SettingsDialog
from soundboard.features.settings.remotehost import RemoteHost
from soundboard.ui.kit.dialogs import modalframe
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)

ADDON = '''
__version__ = "1"
from PySide6.QtWidgets import QLabel


class Addon:
    def __init__(self, host):
        self.host = host
        self.server = host.server(("status", "sounds", "play"),
                                  (b"<p>hi</p>", {"Content-Type": "text/html"}), "test add-on")
        self.stopped = 0

    def card(self, parent=None):
        card, cv = self.host.card("Test add-on", "what it does")
        cv.addWidget(QLabel("the test card"))
        return card

    def stop(self):
        self.stopped += 1
        self.server.stop()


def create(host):
    return Addon(host)
'''


def _module(base, mid, pkg, code, api=1):
    d = base / mid
    (d / pkg).mkdir(parents=True)
    (d / pkg / "__init__.py").write_text(code)
    (d / "module.json").write_text(json.dumps({
        "id": mid, "name": mid.title(), "version": "1", "kind": "remote", "package": pkg,
        "entry": pkg, "api_version": api, "imports": ["PySide6"]}))
    return modules._read(d)


@pytest.fixture(scope="module")
def addon_dir(tmp_path_factory):
    """One folder for the whole file: Python loads a package once per run."""
    base = tmp_path_factory.mktemp("addons")
    _module(base, "test-remote", "remote_test_addon", ADDON)
    return base


@pytest.fixture
def loaded(window, addon_dir, monkeypatch):  # noqa: F811
    monkeypatch.setattr(modules, "discover",
                        lambda dirs=None: [modules._read(addon_dir / "test-remote")])
    window.remctl.remote_addons = window.remctl._load_remote_addons()
    (info, addon), = window.remctl.remote_addons
    assert info.id == "test-remote" and addon is not None, info.error
    yield addon
    addon.stop()


def call(qapp, srv, path, headers=None, method="GET"):
    """(status, body bytes), with Qt answering while the request waits."""
    out = {}

    def run():
        c = http.client.HTTPConnection(srv.host, srv.port, timeout=5)
        c.request(method, path, headers=dict(headers or {}))
        r = c.getresponse()
        out["r"] = (r.status, r.read())
        c.close()
    t = threading.Thread(target=run)
    t.start()
    assert process_events(qapp, lambda: not t.is_alive())
    return out["r"]


def api(qapp, srv, path, key):
    status, body = call(qapp, srv, path, {"X-Token": key} if key else None, "POST")
    return status, json.loads(body or b"null")


def test_a_remote_add_on_for_a_newer_app_is_refused(tmp_path):
    info = _module(tmp_path, "future", "future_pkg", "", api=modules.REMOTE_API[1] + 1)
    assert "needs a newer Onion Board" in info.error


def test_it_loads_and_gets_its_card_on_settings(qapp, window, loaded):  # noqa: F811
    d = SettingsDialog(window, "remote")
    texts = [lb.text() for lb in d.tabs.currentWidget().widget().findChildren(QLabel)]
    assert "Test add-on" in texts and "the test card" in texts
    d.close()
    window.remctl._stop_remote_addons()
    assert loaded.stopped == 1


def test_its_settings_stay_on_this_pc(window, loaded):  # noqa: F811
    loaded.host.settings["token"] = "k"
    assert window.cfg.remote_addons["test-remote"] == {"token": "k"}
    assert "remote_addons" in backup.LOCAL_SETTINGS
    with pytest.raises(ValueError):
        RemoteHost(window, "x").server(("play", "format_the_disk"))


def test_its_server_page_key_and_short_list(qapp, window, loaded):  # noqa: F811
    srv = loaded.server
    assert srv.start(0, "add-on-key", "127.0.0.1")
    assert call(qapp, srv, "/") == (200, b"<p>hi</p>")       # the page needs no key
    assert api(qapp, srv, "/api/status", "")[0] == 401
    status, sounds = api(qapp, srv, "/api/sounds", "add-on-key")
    assert status == 200 and all("color" in s for s in sounds)
    mic = window.cfg.mic_enabled
    status, body = api(qapp, srv, "/api/mic?on=toggle", "add-on-key")
    assert status == 404 and "/api/mic" not in body["endpoints"]
    assert window.cfg.mic_enabled == mic and not window.remote.running
    # what's copied on this PC is never said for a phone (it could be a password)
    assert api(qapp, srv, "/api/play?clipboard=1", "add-on-key")[0] == 403


def test_wrong_keys_lock_an_address_out_for_a_while(qapp, loaded, monkeypatch):
    monkeypatch.setattr(remote, "LOCK_S", 0.3)
    srv = loaded.server
    assert srv.start(0, "add-on-key", "127.0.0.1")
    for _ in range(remote.FAIL_LIMIT):
        assert api(qapp, srv, "/api/status", "guess")[0] == 401
    assert api(qapp, srv, "/api/status", "add-on-key")[0] == 429   # even the right key
    assert process_events(qapp, lambda: not srv.locked("127.0.0.1"), timeout=2)
    assert api(qapp, srv, "/api/status", "add-on-key")[0] == 200


def test_only_local_peers_and_its_own_address(loaded):
    srv = loaded.server
    internet = str(ipaddress.IPv4Address(2 ** 31 + 5))   # an ordinary public address
    assert srv.peer_ok("127.0.0.1") and srv.peer_ok("fe80::1")
    assert not srv.peer_ok(internet) and not srv.peer_ok("nonsense")

    def v4(a, b, c, d):   # (built, so no address is written out)
        return str(ipaddress.IPv4Address(bytes((a, b, c, d))))
    for home in (v4(192, 168, 1, 5), v4(10, 1, 2, 3), v4(172, 20, 0, 1), v4(169, 254, 1, 1),
                 "fd00::1", "::ffff:" + v4(192, 168, 1, 5), "::1"):
        assert srv.peer_ok(home), home
    # ranges Python calls private that aren't a home network: test ranges, the protocol
    # range, the reserved ones, "this network", a carrier's shared range, a mapped public one
    for other in (v4(198, 18, 0, 1), v4(192, 0, 0, 8), v4(240, 0, 0, 1), v4(0, 0, 0, 0),
                  v4(100, 64, 0, 1), v4(192, 0, 2, 1), "2001:db8::1", "::ffff:" + internet):
        assert not srv.peer_ok(other), other
    srv.host, srv.port = "pc.example", 7475
    assert srv.host_ok("pc.example:7475") and not srv.host_ok("evil.example:7475")
    assert not srv.host_ok("localhost:7475")
    loop = remote.RemoteControl(lambda a, p: (200, {}))
    assert loop.peer_ok(internet) and not loop.locked("x")   # Stream Deck side unchanged


def test_away_only_on_tailscales_own_adapter(monkeypatch):
    from soundboard.online.network import tailscale
    shared = str(ipaddress.IPv4Address(0x64400005))
    home = str(ipaddress.IPv4Address(0xC0A80105))
    monkeypatch.setattr(tailscale, "_adapters", lambda: [("Ethernet", [shared])])
    assert tailscale.address() == ""   # an internet provider's, not Tailscale's
    monkeypatch.setattr(tailscale, "_adapters",
                        lambda: [("Ethernet", [home]), ("Tailscale", [shared])])
    assert tailscale.address() == shared
    srv = remote.RemoteControl(lambda a, p: (200, {}), away=True)
    assert srv.lan and srv.peer_ok(shared) and srv.peer_ok("fd7a:115c:a1e0::1")
    for other in (home, "fd00::1", str(ipaddress.IPv4Address(2 ** 31 + 5))):
        assert not srv.peer_ok(other), other
    assert not srv.start(0, "k", "127.0.0.1") and srv.error == remote.no_tailscale()


def test_away_serves_with_the_key_and_stops_with_tailscale(qapp, loaded, monkeypatch):
    from soundboard.online.network import tailscale
    monkeypatch.setattr(tailscale, "address", lambda: "127.0.0.1")
    srv = remote.RemoteControl(lambda a, p: (200, {"ok": a}), away=True, page=("hi", {}))
    closed = []
    srv.closed.connect(closed.append)
    assert srv.start(0, "add-on-key", "127.0.0.1")
    assert api(qapp, srv, "/api/status", "wrong")[0] == 401
    assert api(qapp, srv, "/api/status", "add-on-key")[0] == 200
    monkeypatch.setattr(tailscale, "address", lambda: "")
    srv._check_network()
    assert process_events(qapp, lambda: not srv.running, timeout=3)
    assert closed == [remote.no_tailscale()]


def test_a_broken_remote_add_on_never_stops_the_app(qapp, window, tmp_path,  # noqa: F811
                                                    monkeypatch):
    info = _module(tmp_path, "broken", "broken_remote_addon",
                   "__version__ = '1'\ndef create(host):\n    raise RuntimeError('boom')\n")
    monkeypatch.setattr(modules, "discover", lambda dirs=None: [info])
    loaded = window.remctl._load_remote_addons()
    assert [(i.id, a) for i, a in loaded] == [("broken", None)]
    assert "boom" in info.error
    window.remctl.remote_addons = loaded
    d = SettingsDialog(window, "remote")
    texts = " ".join(lb.text() for lb in d.tabs.currentWidget().widget().findChildren(QLabel))
    assert "Broken" not in texts and "boom" not in texts   # optional: just left out
    d.close()


def test_the_key_never_goes_in_the_url_on_the_wifi(qapp, loaded):
    srv = loaded.server
    assert srv.start(0, "add-on-key", "127.0.0.1")
    assert call(qapp, srv, "/api/status?token=add-on-key")[0] == 401
    assert api(qapp, srv, "/api/status", "add-on-key")[0] == 200
    loop = remote.RemoteControl(lambda a, p: (200, {}))   # Stream Deck side unchanged
    loop.token = "k"
    assert loop.authorised({}, {"token": ["k"]})


def test_a_flood_of_connections_cant_pile_up_threads(qapp, loaded, monkeypatch):
    """A device on the Wi-Fi with no key opening connection after connection: past
    the limit they're closed straight away, and once they go a phone gets in again."""
    import socket
    monkeypatch.setattr(remote, "PEER_CONNECTIONS", 3)
    srv = loaded.server
    assert srv.start(0, "add-on-key", "127.0.0.1")
    server = srv._server

    def handlers():
        # Only this server's request threads: counting every thread in the process
        # picked up other tests' workers starting or ending meanwhile (flaky).
        return sum(getattr(t, "_target", None) == server.process_request_thread
                   for t in threading.enumerate())

    held = [socket.create_connection((srv.host, srv.port), timeout=5) for _ in range(20)]
    for s in held:
        s.sendall(b"GET / HTTP/1.1\r\n")   # half a request: its thread waits for more
    assert process_events(qapp, lambda: handlers() >= 3, timeout=2)
    process_events(qapp, lambda: False, timeout=0.3)
    assert handlers() <= 3
    closed = waiting = 0
    for s in held:
        s.settimeout(0.2)
        try:
            closed += s.recv(1) == b""
        except TimeoutError:   # one of the few let in, still waiting for its request
            waiting += 1
        except OSError:        # reset: closed too
            closed += 1
    assert waiting <= 3 and closed == 20 - waiting
    for s in held:
        s.close()
    assert process_events(qapp, lambda: not srv._server._open, timeout=3)
    assert call(qapp, srv, "/")[0] == 200


def test_never_on_a_network_windows_calls_public(qapp, window, loaded,  # noqa: F811
                                                 monkeypatch):
    """A café's Wi-Fi: no server, whatever Windows Firewall would let in; and one
    already listening stops when its network turns Public, saying so."""
    from soundboard.online.network import netcategory
    srv = loaded.server
    monkeypatch.setattr(netcategory, "category", lambda ip: netcategory.PUBLIC)
    assert not srv.start(0, "add-on-key", "127.0.0.1") and not srv.running
    assert srv.error == remote.public_network()
    monkeypatch.setattr(netcategory, "category", lambda ip: None)   # can't tell: off too
    assert not srv.start(0, "add-on-key", "127.0.0.1") and not srv.running
    assert srv.error == remote.unknown_network()
    monkeypatch.setattr(netcategory, "category", lambda ip: netcategory.PRIVATE)
    assert srv.start(0, "add-on-key", "127.0.0.1")
    asked = []
    monkeypatch.setattr(netcategory, "category",
                        lambda ip: asked.append(threading.current_thread())
                        or netcategory.PRIVATE)
    srv._check_network()
    assert process_events(qapp, lambda: asked and not srv._net_asking, timeout=3)
    process_events(qapp, lambda: False, timeout=0.2)
    assert srv.running
    assert threading.main_thread() not in asked   # asked off the UI thread
    monkeypatch.setattr(netcategory, "category", lambda ip: netcategory.PUBLIC)
    srv._check_network()
    assert process_events(qapp, lambda: not srv.running, timeout=3)
    assert srv.error == remote.public_network()
    assert "Public" in said(window)
    loop = remote.RemoteControl(lambda a, p: (200, {}))   # Stream Deck side: 127.0.0.1
    assert loop.start(0, "k") and loop.running
    loop.stop()


def test_an_unreadable_answer_stops_it_only_the_second_time(qapp, loaded, monkeypatch):
    """One check Windows couldn't answer while the network was known keeps the phone;
    two in a row stop the server (never taken as a home network)."""
    srv = loaded.server
    assert srv.start(0, "add-on-key", "127.0.0.1")
    srv._network_checked(srv._server, remote.unknown_network())
    assert srv.running
    srv._network_checked(srv._server, "")
    srv._network_checked(srv._server, remote.unknown_network())
    assert srv.running   # not in a row
    srv._network_checked(srv._server, remote.unknown_network())
    assert not srv.running and srv.error == remote.unknown_network()


@pytest.mark.real_network_kind
def test_the_network_category_never_raises():
    from soundboard.online.network import netcategory
    assert netcategory.category("203.0.113.9") is None   # no adapter has it
    assert netcategory.category("not an address") is None


def _sig(key, request, ts=None, nonce=None):
    import base64
    import hashlib
    import hmac
    import secrets
    import time
    ts = int(time.time()) if ts is None else ts
    nonce = nonce or secrets.token_urlsafe(16)
    mac = hmac.new(key.encode(), f"{ts}.{nonce}.{request}".encode(), hashlib.sha256)
    return f"{ts}.{nonce}." + base64.urlsafe_b64encode(mac.digest()).decode().rstrip("=")


def test_a_signed_request_never_sends_the_key(qapp, loaded):
    """What someone reading the Wi-Fi sees: a signature good for that one request,
    once, now. Sent again, for another request, old, or made with another key: no."""
    import time
    srv = loaded.server
    assert loaded.host.signed_requests
    assert srv.start(0, "add-on-key", "127.0.0.1")
    good = _sig("add-on-key", "POST /api/sounds")
    assert call(qapp, srv, "/api/sounds", {"X-Sig": good}, "POST")[0] == 200
    assert call(qapp, srv, "/api/sounds", {"X-Sig": good}, "POST")[0] == 401    # replayed
    other = _sig("add-on-key", "POST /api/sounds")
    assert call(qapp, srv, "/api/play?id=x", {"X-Sig": other}, "POST")[0] == 401
    srv.succeeded("127.0.0.1")
    old = _sig("add-on-key", "POST /api/status", ts=int(time.time()) - remote.SIG_WINDOW_S - 5)
    status, body = call(qapp, srv, "/api/status", {"X-Sig": old}, "POST")
    assert status == 401 and abs(json.loads(body)["now"] - time.time()) < 5
    assert call(qapp, srv, "/api/status", {"X-Sig": _sig("guess", "POST /api/status")},
                "POST")[0] == 401
    srv.succeeded("127.0.0.1")
    for junk in ("", "x", "1.2.3", "99999999999999.aaaaaaaaaaaaaaaa.x", ". . .",
                 "\u00b2.aaaaaaaaaaaaaaaa.x", "1\u0663.aaaaaaaaaaaaaaaa.x"):   # ², Arabic 3:
        # digits to isdigit(), not to int(): refused, not a dropped connection
        assert not srv.signed(junk, "POST /api/status")
    assert api(qapp, srv, "/api/status", "add-on-key")[0] == 200   # older Pocket pages


def test_a_signature_from_before_a_restart_is_refused(qapp, loaded):
    """Nonces live in memory only, but the key outlives a restart: a request read off
    the Wi-Fi before it is refused after it, though no nonce of its is remembered."""
    import time
    srv = loaded.server
    before = _sig("add-on-key", "POST /api/status", ts=int(time.time()) - 10)
    assert srv.start(0, "add-on-key", "127.0.0.1")
    srv._nonces.clear()                      # a new launch: nothing remembered
    status, body = call(qapp, srv, "/api/status", {"X-Sig": before}, "POST")
    assert status == 401 and "now" in json.loads(body)
    assert not srv.signed(before, "POST /api/status")
    srv.succeeded("127.0.0.1")
    assert call(qapp, srv, "/api/status", {"X-Sig": _sig("add-on-key", "POST /api/status")},
                "POST")[0] == 200            # signed since: fine
    # a quick restart in the same second: its nonces are still known
    after = _sig("add-on-key", "POST /api/status")
    assert srv.signed(after, "POST /api/status")
    assert srv.start(0, "add-on-key", "127.0.0.1")
    assert not srv.signed(after, "POST /api/status")
    srv.stop()


def test_remembered_nonces_stay_bounded(loaded, monkeypatch):
    monkeypatch.setattr(remote, "NONCES_MAX", 3)
    srv = loaded.server
    srv.token = "k"
    sigs = [_sig("k", "POST /api/status") for _ in range(4)]
    assert all(srv.signed(s, "POST /api/status") for s in sigs[:3])
    assert not srv.signed(sigs[3], "POST /api/status")   # full of fresh ones: refused
    assert len(srv._nonces) == 3


def test_onion_pocket_can_be_removed_from_its_tab_and_add_ons(qapp, window,  # noqa: F811
                                                              monkeypatch):
    """*Remove Onion Pocket* on its tab and on the Add-ons card: asks first, stops it,
    deletes its folder, keeps its settings, and the tab turns back into *Get Onion
    Pocket*. Settings → Remote has no card of its own for it any more."""

    from soundboard.sounds import library
    from soundboard.addons import pocketaddon
    base = library.APP_DIR / "modules"
    info = _module(base, pocketaddon.MODULE_ID, "pocket_remove_test_addon", ADDON)
    monkeypatch.setattr(modules, "discover", lambda dirs=None: [modules._read(info.path)])
    monkeypatch.setattr(pocketaddon, "offered", lambda: True)
    window.tabctl.set_tab_on("pocket", True)
    window.remctl.remote_addons = window.remctl._load_remote_addons()
    window.remctl._pocket_card()
    (info, addon), = window.remctl.remote_addons
    window.cfg.remote_addons[info.id] = {"token": "kept"}
    tab = window.pocket
    assert tab.stack.currentWidget() is tab.have_page
    d = SettingsDialog(window, "remote", lazy=False)
    assert not hasattr(d, "pocket_remove") and not d.pocket_remove_addons.isHidden()
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: False)
    tab.btn_remove.click()
    assert info.path.is_dir() and window.remctl.remote_addons    # said no: nothing happens
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: True)
    d.pocket_remove_addons.click()
    assert not info.path.exists() and window.remctl.remote_addons == []
    assert addon.stopped == 1 and window.cfg.remote_addons[info.id] == {"token": "kept"}
    assert d.pocket_remove_addons.isHidden()   # Add-ons: not installed
    assert tab.stack.currentWidget() is tab.get_page          # the tab offers it again
    d.close()


def test_add_ons_card_checks_reinstalls_and_reports(qapp, window,  # noqa: F811
                                                    monkeypatch):
    """Settings → Add-ons, Onion Pocket's row: Check for updates turns into
    Update to X when GitHub has a newer one, Reinstall swaps in a fresh copy, and
    Report a problem opens the form, naming the add-on and its version."""
    from soundboard.sounds import library
    from soundboard.online.network import net
    from soundboard.addons import pocketaddon
    from soundboard.ui.kit import busy
    base = library.APP_DIR / "modules"
    info = _module(base, pocketaddon.MODULE_ID, "pocket_addons_card_test", ADDON)
    monkeypatch.setattr(modules, "discover", lambda dirs=None: [modules._read(info.path)])
    monkeypatch.setattr(net, "allowed", lambda feature: True)
    window.remctl.remote_addons = window.remctl._load_remote_addons()
    d = SettingsDialog(window, "help")
    b = d.pocket_buttons
    assert b["get"].isHidden() and not b["check"].isHidden()
    monkeypatch.setattr(pocketaddon, "latest",
                        lambda cancelled=None: pocketaddon.Offer("2", "u", "s"))
    b["check"].click()
    assert process_events(qapp, lambda: b["check"].text() == "Update to 2", timeout=3)
    got = []
    monkeypatch.setattr(pocketaddon, "get", lambda offer=None, **k: got.append(offer)
                        or modules._read(info.path))
    b["reinstall"].click()
    assert process_events(qapp, lambda: got and not busy.is_busy(b["reinstall"]), timeout=3)
    assert got == [None] and len(window.remctl.remote_addons) == 1
    b["report"].click()
    assert d.report_box.isVisible() and d.report_box.about == "Onion Pocket 1"
    d.report_box.close()
    d.close()
    window.remctl._stop_remote_addons()
