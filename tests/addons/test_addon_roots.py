"""An add-on's own download on a Windows without the site's root certificate: it checks with
the app's bundled public roots too. A wrong certificate, a proxy and Tor are refused as before.
The add-ons' real scripts run in their own process, through the app's relay."""
import hashlib
import http.server
import io
import json
import shutil
import socket
import ssl
import sys
import threading
import zipfile
from pathlib import Path

import certifi
import pytest

from madeupcerts import Key, certificate
from soundboard.addons import modules
from soundboard.core.reports import usage
from soundboard.online.network import net, netconfig, netlog, netrelay
from soundboard.speech.ai import aivoiceimport, rvcvoices, voicetrainer

ADDONS = Path(__file__).resolve().parent.parent.parent / "addons"
ROOT = "Made Up Public Root"
HOSTS = {"ai-voices": "github.com", "clip-voices": "github.com",
         "voice-import": "huggingface.co", "voice-trainer": "github.com"}
MODEL = ("stream.onnx", "speaker.onnx", "voices.npz")


@pytest.fixture(scope="module")
def keys():
    return {"root": Key(), "site": Key(), "stranger": Key()}


def _model() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name in MODEL:
            z.writestr(name, name)
    return out.getvalue()


BODY = _model()


class _Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):   # noqa: N802 - the library's name
        self.server.asked.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *_a):
        pass


@pytest.fixture
def site(keys, tmp_path, monkeypatch):
    """site(certificate) -> the paths asked for: wherever the relay connects, a local server
    with that certificate answers. Only the app's bundled roots know ROOT."""
    bundled = tmp_path / "Zoë" / "bundled.pem"   # (the app's folder has the user's name in it)
    bundled.parent.mkdir()
    bundled.write_text(certificate(ROOT, keys["root"], ROOT, keys["root"]), "ascii")
    monkeypatch.setattr(certifi, "where", lambda: str(bundled))
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setattr(usage, "used", lambda name: None)
    monkeypatch.setattr(usage, "failed", lambda *a: start.counted.append(a))
    net.configure("direct")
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
                    pass   # the add-on hung up on the certificate
        server = Server(("127.0.0.1", 0), _Page)
        server.asked = []
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def dial(host, port, **kw):
            start.dialled.append(host)
            return (socket.create_connection(server.server_address, 5),
                    netlog.begin(kw.get("feature"), host, port, netlog.RELAY))
        monkeypatch.setattr(netrelay.netconnect, "_open", dial)
        return server.asked
    start.counted, start.dialled = [], []
    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def _addon(tmp_path: Path, name: str) -> modules.ModuleInfo:
    """A copy of the add-on's own scripts, its download step run by this Python."""
    d = tmp_path / name
    d.mkdir()
    for f in (ADDONS / name).iterdir():
        if f.suffix in (".py", ".json"):
            shutil.copy(f, d / f.name)
    sha = hashlib.sha256(BODY).hexdigest()
    if name == "ai-voices":
        (d / "voices.json").write_text(json.dumps({"voices": [], "model": {
            "url": "https://github.com/x/model.zip", "sha256": sha, "bytes": len(BODY)}}), "utf-8")
    elif name == "clip-voices":
        part = {"size": len(BODY), "sha256": sha}
        (d / "pack.json").write_text(json.dumps({
            "base_url": "https://github.com/x/", "total_size": len(BODY),
            "files": [{"path": "a.onnx", **part}], "chunks": [{"name": "a.part1", **part}]}),
            "utf-8")
    steps = json.loads((d / "module.json").read_text("utf-8"))["install"]
    download = next(s for s in steps if "--download" in s)
    script = Path(download[1]).name
    return modules.ModuleInfo(
        id=name, name=name, version="1", description="", kind="service", path=d,
        install_steps=[[sys.executable, *download[1:]]],
        command=[sys.executable, f"{{dir}}/{script}"])


def _good(keys, host: str) -> str:
    return certificate(host, keys["site"], ROOT, keys["root"], host)


@pytest.mark.parametrize("name", HOSTS)
def test_an_addons_download_works_before_windows_has_the_root(site, keys, tmp_path, name):
    asked = site(_good(keys, HOSTS[name]))
    lines = []
    worked = modules.install(_addon(tmp_path, name), lines.append)
    assert asked, "\n".join(lines)   # it got past the certificate
    assert set(site.dialled) == {HOSTS[name]}
    if name in ("ai-voices", "clip-voices"):   # (the others' files are fixed by their SHA-256)
        assert worked, "\n".join(lines)


def test_an_rvc_import_gets_its_files_too(site, keys, tmp_path, monkeypatch):
    asked = site(_good(keys, "github.com"))
    real = aivoiceimport._run
    monkeypatch.setattr(aivoiceimport, "_run", lambda argv, *a: (
        0 if "pip" in argv else real(argv, *a)))
    monkeypatch.setattr(modules, "cpp_runtime", lambda venv: None)
    with pytest.raises(aivoiceimport.Failed, match="checksum is wrong"):   # not the real files
        rvcvoices.setup(_addon(tmp_path, "voice-import"))
    assert [p.rsplit("/", 1)[1] for p in asked] == ["rvc-shared.zip"]


def test_the_trainers_repair_gets_its_files_too(site, keys, tmp_path, monkeypatch):
    asked = site(_good(keys, "github.com"))
    monkeypatch.setattr(modules, "runtime_step", lambda venv: None)
    events, ended = [], threading.Event()

    def on_event(ev):
        events.append(ev)
        if ev["type"] == "ended":
            ended.set()
    voicetrainer.Run(_addon(tmp_path, "voice-trainer"), ["--download"], on_event).start()
    assert ended.wait(60)
    assert len(asked) == 1, events


def _refused(site, tmp_path, asked, name="ai-voices"):
    assert not modules.install(_addon(tmp_path, name), lambda line: None)
    assert asked == [] and site.dialled   # it connected, and asked for nothing
    assert site.counted == [("addon-step", name, "download", "cert")]


@pytest.mark.parametrize("wrong", ["swapped", "name", "expired"])
def test_a_wrong_certificate_is_still_refused(site, keys, tmp_path, wrong):
    host = "github.com"
    cert = {
        "swapped": lambda: certificate(host, keys["site"], "Web Shield Root", keys["stranger"],
                                       host),
        "name": lambda: certificate("other", keys["site"], ROOT, keys["root"],
                                    "other.example.com"),
        "expired": lambda: certificate(host, keys["site"], ROOT, keys["root"], host, days=-1),
    }[wrong]()
    _refused(site, tmp_path, site(cert))


@pytest.mark.parametrize("mode", [net.PROXY, net.TOR])
def test_never_through_a_proxy_or_tor(site, keys, tmp_path, monkeypatch, mode):
    asked = site(_good(keys, "github.com"))
    monkeypatch.setattr(netconfig, "_mode", mode)
    _refused(site, tmp_path, asked)


def test_only_our_own_downloads_get_the_public_roots(site, tmp_path, monkeypatch):
    """Not pip, not another add-on's step, and never in place of a list the user set."""
    got = []

    def step(argv, cwd, on_line, public_roots=False):
        got.append(public_roots)
        return 0, []
    monkeypatch.setattr(modules, "_run_step", step)
    m = _addon(tmp_path, "ai-voices")
    pip = [sys.executable, "-m", "pip", "install", "x"]
    m.install_steps = [pip, *m.install_steps]
    assert modules.install(m, lambda line: None) and got == [False, True]
    m.id, got[:] = "somebody-elses", []
    assert modules.install(m, lambda line: None) and got == [False, False]
    assert "SSL_CERT_FILE" not in net.child_env("addons")
    assert net.child_env("addons", public_roots=True)["SSL_CERT_FILE"] == certifi.where()
    monkeypatch.setenv("SSL_CERT_FILE", "mine.pem")
    assert net.child_env("addons", public_roots=True)["SSL_CERT_FILE"] == "mine.pem"
