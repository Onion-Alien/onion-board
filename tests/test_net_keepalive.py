"""soundboard.online.network.nethttp's kept connections: a run of GETs to one site shares one
connection, and nothing that decides whether or how a request may go is skipped for it
(the route, the switches, Offline mode, a body cut short, a site that hung up)."""
import http.server
import socket
import threading
import time

import pytest

from conftest import ipv4_only
from fakeproxy import Socks5
from soundboard.online.network import net, netconfig, nethttp, netlog

F = "app_update"   # any switched-on feature


@pytest.fixture(autouse=True)
def fresh_pool():
    nethttp._pool.clear()
    yield
    nethttp._pool.clear()
    net.configure(net.DIRECT)
    netconfig.configure_features()


class Site:
    """An HTTP/1.1 server on 127.0.0.1 that keeps connections open and counts them."""

    def __init__(self):
        self.connections = 0
        self.methods: list[str] = []
        srv = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def setup(self):
                srv.connections += 1
                super().setup()

            def _answer(self, body: bytes):
                self.send_response(200)
                if self.path.startswith("/chunked"):
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for part in (body[:3], body[3:]):
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                    self.wfile.write(b"0\r\n\r\n")
                    return
                self.send_header("Content-Length", str(len(body)))
                if self.path.startswith("/bye"):
                    self.send_header("Connection", "close")
                    self.close_connection = True
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def do_GET(self):
                srv.methods.append("GET")
                body = (b"x" * 200_000 if self.path.startswith("/big")
                        else f"hello {self.path}".encode())
                self._answer(body)

            def do_HEAD(self):
                srv.methods.append("HEAD")
                self._answer(b"hello")

            def do_POST(self):
                srv.methods.append("POST")
                n = int(self.headers.get("Content-Length") or 0)
                self._answer(b"got " + self.rfile.read(n))

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass   # connections these tests cut off

        self.httpd = Server(("127.0.0.1", 0), H)
        self.port = ipv4_only(self.httpd.server_address[1])
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def site():
    s = Site()
    yield s
    s.close()


def entry(port: int) -> netlog.Entry:
    """The activity entry of the one connection to `port` (a fresh copy)."""
    [e] = [e for e in netlog.entries() if e.port == port]
    return e


def get(url: str, feature: str = F) -> bytes:
    with net.urlopen(url, timeout=5, feature=feature) as r:
        return r.read()


def test_a_run_of_gets_shares_one_connection_and_logs_each_request(site):
    netlog.clear()
    for i in range(4):
        assert get(site.url(f"/p{i}")) == f"hello /p{i}".encode()
    assert site.connections == 1
    e = entry(site.port)
    assert [r.split(" →")[0] for r in e.requests] == [f"GET /p{i}" for i in range(4)]
    assert all(r.endswith("200 OK") for r in e.requests)
    assert e.state == netlog.CONNECTED            # kept: still open
    nethttp._pool.clear()
    assert entry(site.port).state == netlog.CLOSED               # closed with the connection


def test_a_chunked_answer_read_to_its_end_is_kept_too(site):
    assert get(site.url("/chunked")) == b"hello /chunked"
    assert get(site.url("/chunked2")) == b"hello /chunked2"
    assert site.connections == 1


def test_head_is_kept_and_post_never_is(site):
    with net.urlopen(nethttp.urllib.request.Request(site.url("/h"), method="HEAD"),
                     timeout=5, feature=F) as r:
        assert r.status == 200
    assert get(site.url("/after-head")) == b"hello /after-head"
    assert site.connections == 1
    for _ in range(2):
        with net.urlopen(nethttp.urllib.request.Request(site.url("/post"), data=b"hi"),
                         timeout=5, feature=F) as r:
            assert r.read() == b"got hi"
    assert site.connections == 3                  # a new one each, closed after
    assert site.methods == ["HEAD", "GET", "POST", "POST"]


def test_an_answer_not_read_to_the_end_closes_its_connection(site):
    with net.urlopen(site.url("/big"), timeout=5, feature=F) as r:
        assert len(r.read(1000)) == 1000          # the rest is left unread
    assert get(site.url("/next")) == b"hello /next"
    assert site.connections == 2


def test_a_site_saying_close_isnt_kept(site):
    assert get(site.url("/bye")) == b"hello /bye"
    assert get(site.url("/next")) == b"hello /next"
    assert site.connections == 2


def test_a_connection_cut_off_meanwhile_is_never_used(site):
    assert get(site.url("/a")) == b"hello /a"
    [kept] = [c for v in nethttp._pool._idle.values() for c, _ in v]
    socket.socket.shutdown(kept.sock, socket.SHUT_RDWR)   # (as _drop_live does)
    assert get(site.url("/b")) == b"hello /b"
    assert site.connections == 2 and kept.sock is None


def test_a_kept_connection_the_site_closed_is_retried_on_a_new_one(site, monkeypatch):
    assert get(site.url("/a")) == b"hello /a"
    # the site closes it just after the health check: the GET goes out on a new one
    monkeypatch.setattr(nethttp, "_usable", lambda conn: True)
    [kept] = [c for v in nethttp._pool._idle.values() for c, _ in v]
    socket.socket.shutdown(kept.sock, socket.SHUT_RDWR)
    assert get(site.url("/b")) == b"hello /b"
    assert site.connections == 2


def test_another_feature_or_route_gets_its_own_connection(site):
    get(site.url("/a"))
    get(site.url("/b"), feature="sound_store")
    assert site.connections == 2
    with net.urlopen(site.url("/c"), timeout=5, feature=F, direct=True) as r:
        r.read()
    assert site.connections == 3


def test_a_changed_connection_setting_drops_kept_ones(site):
    socks = Socks5({"site.test": ("127.0.0.1", site.port)})
    try:
        net.configure(net.PROXY, socks.url())
        url = f"http://site.test:{site.port}/x"
        assert get(url) == b"hello /x" and get(url) == b"hello /x"
        assert len(socks.asked) == 1              # one route set up for both
        net.configure(net.DIRECT)
        net.configure(net.PROXY, socks.url())     # a new generation: a new route
        assert get(url) == b"hello /x"
        assert len(socks.asked) == 2
    finally:
        socks.close()


def test_switched_off_or_offline_a_kept_connection_isnt_used(site):
    socks = Socks5({"site.test": ("127.0.0.1", site.port)})
    try:
        net.configure(net.PROXY, socks.url())
        url = f"http://site.test:{site.port}/x"
        get(url)
        [kept] = [c for v in nethttp._pool._idle.values() for c, _ in v]
        netconfig.configure_features(offline=True)
        with pytest.raises(net.FeatureOff):
            get(url)
        assert nethttp._pool.take(kept.pool_key) is None   # stale: closed, not handed out
        assert kept.sock is None
        netconfig.configure_features()
        assert get(url) == b"hello /x"
        assert len(socks.asked) == 2
    finally:
        socks.close()


def test_idle_connections_are_closed_after_a_while(site, monkeypatch):
    monkeypatch.setattr(nethttp, "POOL_IDLE_S", 0.2)
    netlog.clear()
    get(site.url("/a"))
    assert entry(site.port).state == netlog.CONNECTED
    deadline = time.monotonic() + 5
    while entry(site.port).state != netlog.CLOSED and time.monotonic() < deadline:
        time.sleep(0.05)
    assert entry(site.port).state == netlog.CLOSED and not nethttp._pool._idle


def test_the_pool_stays_small(site, monkeypatch):
    monkeypatch.setattr(nethttp, "POOL_PER_SITE", 1)
    results = []

    def one(i):
        results.append(get(site.url(f"/t{i}")))
    ts = [threading.Thread(target=one, args=(i,)) for i in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert len(results) == 4
    assert sum(map(len, nethttp._pool._idle.values())) <= 1
