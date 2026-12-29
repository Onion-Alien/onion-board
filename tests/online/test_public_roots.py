"""A Windows without a site's root certificate: our own downloads try the public roots that
come with the app; a wrong certificate, a proxy and any other site are refused as before."""
import http.server
import socket
import ssl
import threading
import urllib.error
import urllib.request

import pytest

from madeupcerts import Key, certificate
from soundboard.core.diagnostics import errors
from soundboard.online.network import net, netconfig, nethttp

ROOT = "Made Up Public Root"


@pytest.fixture(scope="module")
def keys():
    return {"root": Key(), "site": Key(), "stranger": Key()}


class _Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):   # noqa: N802 - the library's name
        self.server.asked.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *_a):
        pass


@pytest.fixture
def site(keys, tmp_path, monkeypatch):
    """site(certificate) -> the requests that got through: every host is a local server
    with that certificate, Windows' store lacks its root and the bundled roots have it."""
    root = tmp_path / "bundled.pem"
    root.write_text(certificate(ROOT, keys["root"], ROOT, keys["root"]), "ascii")
    bundled = ssl.create_default_context(cafile=str(root))
    windows = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)   # checks everything, trusts nobody yet
    monkeypatch.setattr(nethttp.sys, "platform", "win32")
    monkeypatch.setattr(nethttp, "_tls_context", lambda renew=False: windows)
    monkeypatch.setattr(nethttp, "_community_tls_context", lambda: bundled)
    servers = []

    def start(cert: str) -> list:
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
        server = Server(("127.0.0.1", 0), _Page)
        server.asked = []
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def dial(conn):
            from soundboard.online.network import netlog
            return (socket.create_connection(server.server_address, 5),
                    netlog.begin(conn.feature, conn.host, 443, netlog.APP))
        monkeypatch.setattr(nethttp._HTTPSConnection, "_dial", dial)
        return server.asked
    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def _ask(host: str, feature: str) -> bytes:
    with net.urlopen(urllib.request.Request(f"https://{host}/x"), timeout=5,
                     feature=feature) as r:
        return r.read()


def _refused(host: str, feature: str) -> ssl.SSLCertVerificationError:
    with pytest.raises(urllib.error.URLError) as e:
        _ask(host, feature)
    assert isinstance(e.value.reason, ssl.SSLCertVerificationError)
    return e.value.reason


@pytest.mark.parametrize("feature, host", [
    ("addons", "api.github.com"), ("addons", "github.com"),
    ("addons", "release-assets.githubusercontent.com"), ("addons", "api.nuget.org"),
    ("app_update", "api.github.com"), ("sound_packs", "raw.githubusercontent.com"),
    ("ytdlp_update", "pypi.org"), ("ytdlp_update", "files.pythonhosted.org"),
    ("ffmpeg_download", "www.gyan.dev"), ("tor_download", "dist.torproject.org"),
    ("voices", "huggingface.co"), ("voices", "us.aws.cdn.hf.co"),
    ("sound_store", "onion-board-store.onion-alien.workers.dev"),
    ("usage_stats", "onion-board-store.onion-alien.workers.dev"),   # the mic log's
    ("usage_stats", "onion-board-count.onion-alien.workers.dev")])
def test_our_downloads_work_before_windows_has_the_root(site, keys, feature, host):
    """A fresh Windows fetches a root the first time its own programs need it. Before that,
    Get Onion Pocket and Get AI voices failed on GitHub's certificate, every time."""
    asked = site(certificate(host, keys["site"], ROOT, keys["root"], host))
    assert _ask(host, feature) == b"ok" and asked == ["/x"]


def test_a_swapped_certificate_is_still_refused(site, keys):
    """A security program (or anyone on the way) answering for GitHub with its own root,
    one neither Windows nor the app knows: nothing is asked, and it's said in plain words."""
    from soundboard.addons import aiaddon, pocketaddon
    host = "api.github.com"
    swapped = certificate(host, keys["site"], "Web Shield Root", keys["stranger"], host)
    root = certificate("Web Shield Root", keys["stranger"], "Web Shield Root", keys["stranger"])
    for cert in (swapped, swapped + root):   # its root left out, or sent along
        asked = site(cert)
        e = _refused(host, "addons")
        assert asked == []
        assert aiaddon.friendly(urllib.error.URLError(e)) == errors.web_blocked()
        assert pocketaddon.friendly(urllib.error.URLError(e)) == errors.web_blocked()


def test_a_wrong_name_or_an_expired_certificate_is_still_refused(site, keys):
    host = "api.github.com"
    asked = site(certificate("other", keys["site"], ROOT, keys["root"], "other.example.com"))
    assert _refused(host, "addons").verify_code in (20, 62)
    old = site(certificate(host, keys["site"], ROOT, keys["root"], host, days=-1))
    assert _refused(host, "addons").verify_code in (10, 20)
    assert asked == old == []


@pytest.mark.parametrize("feature, host", [
    ("addons", "example.com"), ("addons", "evilgithub.com"), ("voices", "hf.co.example.com"),
    ("voice_servers", "github.com"),        # an address the user typed in
    ("sounds_web", "github.com"), ("radio", "github.com")])
def test_other_sites_only_get_windows_roots(site, keys, feature, host):
    asked = site(certificate(host, keys["site"], ROOT, keys["root"], host))
    _refused(host, feature)
    assert asked == []


@pytest.mark.parametrize("mode", [net.PROXY, net.TOR])
def test_never_through_a_proxy_or_tor(site, keys, mode, monkeypatch):
    asked = site(certificate("github.com", keys["site"], ROOT, keys["root"], "github.com"))
    monkeypatch.setattr(netconfig, "_mode", mode)
    _refused("github.com", "addons")
    assert asked == []
