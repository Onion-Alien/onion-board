"""A Windows without a site's root certificate, and no way to fetch it: the radio's station
list and Twitch's live events (both on Qt's own TLS) try the public roots that come with the
app; a wrong certificate, a proxy, Tor and any other address are refused as before."""
import base64
import hashlib
import http.server
import json
import socket
import ssl
import threading
import urllib.parse
from types import SimpleNamespace

import certifi
import pytest
from PySide6.QtCore import QUrl

from conftest import process_events
from madeupcerts import Key, certificate
from soundboard.control.api import twitchlink
from soundboard.features.radio import radiodir, radiostation
from soundboard.online.network import net, netconfig, netconnect, netlog, nethttp
from soundboard.online.services import twitch

ROOT = "Made Up Public Root"
RADIO = "all.api.radio-browser.info"
TWITCH = "eventsub.wss.twitch.tv"
STATIONS = json.dumps([{"stationuuid": "u1", "name": "One", "url": "https://one.example.com/s",
                        "url_resolved": "https://one.example.com/s", "geo_lat": 1.0,
                        "geo_long": 2.0}]).encode()
WELCOME = json.dumps({"metadata": {"message_type": "session_welcome"},
                      "payload": {"session": {"id": "s1"}}}).encode()


@pytest.fixture(scope="module")
def keys():
    return {"root": Key(), "site": Key(), "stranger": Key()}


class _Site(http.server.BaseHTTPRequestHandler):
    """The station list, or Twitch's socket saying welcome."""
    def do_GET(self):   # noqa: N802 - the library's name
        self.server.asked.append(self.headers["Host"])
        key = self.headers.get("Sec-WebSocket-Key")
        if self.server.leads_to:
            self.send_response(302)
            self.send_header("Location", self.server.leads_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif key:
            sha = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode(),
                               usedforsecurity=False).digest()
            self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                             b"Connection: Upgrade\r\nSec-WebSocket-Accept: "
                             + base64.b64encode(sha) + b"\r\n\r\n"
                             + bytes((0x81, len(WELCOME))) + WELCOME)
            self.rfile.read(1)   # until the app goes
        else:
            self.send_response(200)
            self.send_header("Content-Length", str(len(STATIONS)))
            self.end_headers()
            self.wfile.write(STATIONS)

    def log_message(self, *_a):
        pass


@pytest.fixture
def site(qapp, keys, tmp_path, monkeypatch):
    """site(certificate) -> the requests that got through: every host is a local server with
    that certificate, whose root only the bundled list has (Windows can't fetch a made-up
    one). site.tries: the host of each connection the relay made."""
    root = tmp_path / "bundled.pem"
    root.write_text(certificate(ROOT, keys["root"], ROOT, keys["root"]), "ascii")
    monkeypatch.setattr(certifi, "where", lambda: str(root))
    servers = []

    def start(cert: str, leads_to: str = "") -> list:
        file = tmp_path / "site.pem"
        file.write_text(cert + keys["site"].pem(), "ascii")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(file)

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def finish_request(self, request, client_address):
                try:
                    with ctx.wrap_socket(request, server_side=True) as s:
                        super().finish_request(s, client_address)
                except OSError:
                    pass   # the app hung up on the certificate
        server = Server(("127.0.0.1", 0), _Site)
        server.asked, server.leads_to = [], leads_to
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def dial(host, port, *_a, feature=None, **_k):
            start.tries.append(host)
            return (socket.create_connection(server.server_address, 5),
                    netlog.begin(feature, host, port, netlog.RELAY))
        monkeypatch.setattr(netconnect, "_open", dial)
        return server.asked
    start.tries = []
    monkeypatch.setattr(radiodir, "_nam", None)   # no connection kept from another test
    monkeypatch.setattr(radiodir, "_roots_nam", None, raising=False)
    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def _radio(qapp, tmp_path, host=RADIO):
    """What asking `host` for stations gave: the stations, or None when it failed."""
    d = radiodir.RadioDirectory(tmp_path, bases=(f"https://{host}",))
    out = []
    d._get("/json/stations", out.append, lambda _why: out.append(None))
    assert process_events(qapp, lambda: out, timeout=20)
    return out[0]


@pytest.fixture
def link(qapp, monkeypatch):
    """A TwitchLink with no window: what it did after opening its socket."""
    t = twitchlink.TwitchLink(SimpleNamespace(cfg=SimpleNamespace(twitch_token="")))
    t.got = []
    monkeypatch.setattr(t, "_subscribe", lambda sid: t.got.append(sid))
    later = t._later
    monkeypatch.setattr(t, "_later", lambda why: (later(why), t.got.append("lost")))
    yield t
    t.quit()


def _twitch(qapp, link, url=f"wss://{TWITCH}/ws"):
    link._open(url)
    assert process_events(qapp, lambda: link.got, timeout=20)
    return link.got[0]


def _for(host, keys, **kw):
    return certificate(host, keys["site"], ROOT, keys["root"], host, **kw)


@pytest.mark.parametrize("host", [
    urllib.parse.urlsplit(b).hostname for b in radiostation.API_BASES])
def test_the_station_list_loads_without_windows_having_the_root(qapp, site, keys, tmp_path,
                                                               host):
    asked = site(_for(host, keys))
    assert _radio(qapp, tmp_path, host)
    assert len(asked) == 1 and site.tries == [host, host]


def test_twitch_connects_without_windows_having_the_root(qapp, site, keys, link):
    asked = site(_for(TWITCH, keys))
    assert _twitch(qapp, link, twitch.EVENTSUB_WS) == "s1"
    assert len(asked) == 1 and site.tries == [TWITCH, TWITCH]


def test_a_refused_certificate_never_crashes_the_app(qapp, site, keys, link):
    """Closing the socket again from its own `disconnected` was an access violation: Onion
    Board closed itself each time Twitch's certificate was refused."""
    host = "stream.example.com"   # one try each
    site(_for(host, keys))
    for _i in range(5):
        link.got.clear()
        assert _twitch(qapp, link, f"wss://{host}/ws") == "lost"
        assert link._sock is None and link._retry.isActive()
        qapp.processEvents()   # the socket is freed
    assert len(site.tries) == 5


def test_twitch_moving_us_to_another_socket_works_too(qapp, site, keys, link):
    site(_for(TWITCH, keys))
    link._sock = old = SimpleNamespace(
        disconnected=SimpleNamespace(disconnect=lambda: None), close=lambda: None,
        state=lambda: None, deleteLater=lambda: None)
    link._open(f"wss://{TWITCH}/ws?moved=1", moving=True)
    assert process_events(qapp, lambda: link._sock is not old, timeout=20)
    assert link._next is None and link.got == []   # the subscriptions came along


@pytest.mark.parametrize("bad", ["swapped", "swapped, root sent", "wrong name", "expired"])
def test_a_wrong_certificate_is_still_refused(qapp, site, keys, tmp_path, link, bad):
    def cert(host):
        if bad == "wrong name":
            return _for("other.example.com", keys)
        if bad == "expired":
            return _for(host, keys, days=-1)
        shield, k = "Web Shield Root", keys["stranger"]
        return (certificate(host, keys["site"], shield, k, host)
                + (certificate(shield, k, shield, k) if "sent" in bad else ""))
    asked = site(cert(RADIO))
    assert _radio(qapp, tmp_path) is None and asked == []
    asked = site(cert(TWITCH))
    assert _twitch(qapp, link) == "lost" and asked == []
    assert site.tries == [RADIO, RADIO, TWITCH, TWITCH]   # one more try, then no


@pytest.mark.parametrize("mode", [net.PROXY, net.TOR])
def test_never_through_a_proxy_or_tor(qapp, site, keys, tmp_path, link, monkeypatch, mode):
    monkeypatch.setattr(netconfig, "_mode", mode)
    monkeypatch.setattr(radiodir, "_on_tor", lambda: False)   # no new Tor routes here
    asked = site(_for(RADIO, keys))
    assert _radio(qapp, tmp_path) is None and asked == []
    asked = site(_for(TWITCH, keys))
    assert _twitch(qapp, link) == "lost" and asked == []
    assert site.tries == [RADIO, TWITCH]


def test_other_addresses_only_get_windows_roots(qapp, site, keys, tmp_path, link):
    host = "stream.example.com"
    asked = site(_for(host, keys))
    assert _radio(qapp, tmp_path, host) is None
    assert _twitch(qapp, link, f"wss://{host}/ws") == "lost"
    assert asked == [] and site.tries == [host, host]
    # a station's own stream, by either way in
    assert not net.qt_try_roots("radio", QUrl(f"https://{host}/s"))
    assert not nethttp._public_host("radio", host)


def test_the_second_try_never_follows_to_another_site(qapp, site, keys, tmp_path):
    """The extra roots are for the station list's own server, not for where it points."""
    asked = site(_for(RADIO, keys), leads_to="https://other.example.com/list")
    assert _radio(qapp, tmp_path) is None
    assert len(asked) == 1 and set(site.tries) == {RADIO}
