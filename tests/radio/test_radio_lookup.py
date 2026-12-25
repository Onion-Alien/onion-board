"""A station's name looked up before it plays: what a VPN app, an IPv6-only connection, an ad
blocker or no internet answers, what's said then, and that it's counted once with why."""
import socket

import pytest

from conftest import process_events
from soundboard.core.reports import usage
from soundboard.features.radio import radio, radiostation
from soundboard.features.radio.radio import RadioDirectory, RadioPlayer, Station
from soundboard.online.network import net, netconnect
from test_radio import dead_base, server, tab  # noqa: F401

SITE = "93.184.216.34"        # an ordinary address on the internet
FAKE = "198.18.0.5"           # a VPN app's stand-in ("fake IP" mode)
LAN = ".".join(map(str, (192, 168, 1, 1)))


def nat64(v4: str) -> str:
    """An IPv4 site's address on an IPv6-only connection (RFC 6052)."""
    return "64:ff9b::" + ":".join(f"{int(a) << 8 | int(b):x}" for a, b in
                                  [v4.split(".")[:2], v4.split(".")[2:]])


def answers(monkeypatch, *ips, only=None):
    """Every name (or `only` that one) answers `ips`; none: it isn't found."""
    real = socket.getaddrinfo

    def look(host, port=None, *a, **k):
        if host == "127.0.0.1" or only not in (None, host):
            return real(host, port, *a, **k)
        if not ips:
            raise socket.gaierror(11001, "getaddrinfo failed")
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 (ip, port or 0)) for ip in ips]
    monkeypatch.setattr(socket, "getaddrinfo", look)


def on_the_internet(monkeypatch, ip=SITE):
    """station.example answers `ip`, and a connection to that reaches the test's server.
    The addresses connected to."""
    answers(monkeypatch, ip, only="station.example")
    real, dialled = socket.create_connection, []

    def dial(at, *a, **k):
        if at[0] == ip:
            dialled.append(at[0])
            at = ("127.0.0.1", at[1])
        return real(at, *a, **k)
    monkeypatch.setattr(socket, "create_connection", dial)
    net.configure(net.DIRECT)
    return dialled


@pytest.fixture
def counted(monkeypatch):
    got = []
    monkeypatch.setattr(usage, "failed", lambda what, *d: got.append((what, *d)))
    return got


@pytest.mark.parametrize("ips", [
    (SITE,), (FAKE,), (nat64(SITE),), (SITE, nat64(SITE)),
    (FAKE, "fc00::5"),        # sing-box, Xray: an IPv6 stand-in beside the IPv4 one
    ("fdfe:dcba:9876::5", FAKE),
])
def test_a_real_station_is_played_whatever_the_network_calls_it(monkeypatch, ips):
    """A VPN app's or an IPv6-only connection's answers were taken for the home network:
    every station said "This station points into your home network"."""
    answers(monkeypatch, *ips)
    assert not radio._name_trouble("station.example")


@pytest.mark.parametrize("ips, word", [
    ((LAN,), "lan"), ((SITE, LAN), "lan"), (("fd00::1",), "lan6"), (("fc00::5",), "lan6"),
    ((nat64(LAN),), "lan"), ((nat64("127.0.0.1"),), "this-pc"), (("127.0.0.1",), "this-pc"),
    (("0.0.0.0",), "nowhere"), (("::",), "nowhere"), (("::1",), "this-pc"),
    (("169.254.10.20",), "link-local"), ((".".join(map(str, (100, 64, 0, 1))),), "shared"),
    (("240.0.0.1",), "reserved"), (("::ffff:" + LAN,), "lan"),
])
def test_a_name_that_leads_home_is_refused_by_both_checks(monkeypatch, ips, word):
    answers(monkeypatch, *ips)
    assert radio._name_trouble("station.example") == word
    dialled = []
    monkeypatch.setattr(socket, "create_connection", lambda at, *a: dialled.append(at))
    with pytest.raises(net.LeadsHome):
        netconnect._connect_away("station.example", 80, 5)
    assert dialled == []


def test_beside_a_vpns_stand_in_only_that_one_is_connected_to(monkeypatch):
    answers(monkeypatch, "fc00::5", LAN, FAKE)
    dialled = []
    monkeypatch.setattr(socket, "create_connection",
                        lambda at, *a: dialled.append(at) or "sock")
    assert netconnect._connect_away("station.example", 80, 5) == "sock"
    assert dialled == [(FAKE, 80)]


@pytest.mark.parametrize("ip", [FAKE, nat64(SITE)])
def test_a_station_plays_through_a_vpns_or_ipv6_only_answer(qapp, server, monkeypatch, ip):  # noqa: F811
    """The whole way: the look-up, FFmpeg, the relay and its own look-up, then sound. The
    connection to `ip` goes to the test's server, as the VPN app carries it to the site."""
    dialled = on_the_internet(monkeypatch, ip)
    p, sound, errors = RadioPlayer(), [], []
    p.audio.connect(sound.append)
    p.error.connect(errors.append)
    try:
        p.play(Station(uuid="u", name="S",
                       url=server.base.replace("127.0.0.1", "station.example") + "/stream.wav"))
        assert process_events(qapp, lambda: sound or errors, timeout=20)
        assert sound and not errors and dialled == [ip]
    finally:
        p.shutdown()


@pytest.mark.parametrize("ips, want", [
    (("0.0.0.0",), lambda: radio.radio_blocked()),
    (("127.0.0.1",), lambda: radio.radio_blocked()),
    ((LAN,), lambda: "This station points into your home network, so it isn't played."),
    ((), lambda: "Couldn't reach the internet (the address couldn't be looked up)."),
])
def test_a_station_not_opened_says_why_and_is_no_warning(qapp, monkeypatch, caplog, counted,
                                                         ips, want):
    answers(monkeypatch, *ips)
    p, errors, opens = RadioPlayer(), [], []
    p._open = lambda: opens.append(1)
    p.error.connect(errors.append)
    for i in range(3):   # Try again, another one, another one
        p.play(Station(uuid=str(i), name="S", url=f"http://fm{i}.example.com/live"))
        assert process_events(qapp, lambda i=i: len(errors) > i, timeout=5)
    assert errors == [want()] * 3 and opens == [] and p.status == "error"
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    assert {c[:2] for c in counted} == {("radio-station", "name")} and len(set(counted)) == 1


def test_one_dead_name_isnt_no_internet(monkeypatch):
    """Only that station's name isn't found: it fails to connect, "not on the air"."""
    answers(monkeypatch, only="gone.example")
    monkeypatch.setattr(radiostation, "API_BASES", ("http://127.0.0.1",))
    assert radio._name_trouble("gone.example") == ""


def test_the_count_sends_a_reason_once(qapp, monkeypatch):
    answers(monkeypatch, "0.0.0.0")
    monkeypatch.setattr(usage, "_failed", set())
    sent = []
    monkeypatch.setattr(usage, "note", sent.append)
    p, errors = RadioPlayer(), []
    p.error.connect(errors.append)
    for i in range(5):
        p.play(Station(uuid=str(i), name="S", url=f"http://fm{i}.example.com/live"))
        assert process_events(qapp, lambda i=i: len(errors) > i, timeout=5)
    assert len(sent) == 1 and "fm0" not in str(sent) and "0.0.0.0" not in str(sent)


def test_a_dead_station_is_counted_with_a_word_not_its_address(qapp, caplog, counted):
    p, errors = RadioPlayer(), []
    p.error.connect(errors.append)
    try:
        p.play(Station(uuid="u", name="Gone", url=dead_base() + "/nothing"))
        assert process_events(qapp, lambda: errors, timeout=20)
    finally:
        p.shutdown()
    assert [c[0] for c in counted] == ["radio-station"] and "127.0.0.1" not in str(counted)
    assert errors == [radio.station_off_air()]
    assert not [r for r in caplog.records if r.levelname == "WARNING" and "radio" in r.name]


@pytest.mark.parametrize("path, word", [("/gone", "http-404"), ("/stream.wav", "http-200")])
def test_what_a_failed_stations_server_says_is_counted(qapp, server, app_dir, counted,  # noqa: F811
                                                       path, word):
    """Qt only says it couldn't open the stream. Its neighbours' answers aren't counted."""
    from soundboard.features.radio import radiodead
    s, near = (Station(uuid=u, name=u, url=server.base + p)
               for u, p in (("s", path), ("near", "/gone2")))
    check = radiodead.DeadCheck()
    check.check(s, [near])
    assert process_events(qapp, lambda: not check._busy and not check._queue, timeout=10)
    assert counted == [("radio-station", "server", word)]


# ---------------------------------------------------------------- the station list
def test_the_list_has_a_second_server():
    """all. and de2. both led to de1's machine: with it down there was no list."""
    hosts = [b.split("//")[1].split(".")[0] for b in radio.API_BASES]
    assert hosts[0] == "all" and {"de1", "fi1"} <= set(hosts) and "de2" not in hosts


def test_a_list_blocked_on_the_network_isnt_blamed_on_the_internet(qapp, tmp_path, monkeypatch,
                                                                  counted, caplog):
    """A web filter answering for the directory: "check your internet" was wrong, with
    everything else working."""
    answers(monkeypatch, "0.0.0.0")
    net.configure(net.DIRECT)
    d, fails = RadioDirectory(tmp_path, bases=("https://list.example.com",
                                               "https://list2.example.com")), []
    d.failed.connect(lambda _k, m: fails.append(m))
    d.load_globe(force=True)
    assert process_events(qapp, lambda: fails, timeout=10)
    assert fails == [radio.radio_blocked()]
    assert counted == [("radio-list", "home")]
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


@pytest.mark.parametrize("why, said", [("tls", True), ("home", True), ("http-403", True),
                                       ("dns", False), ("no-answer", False),
                                       ("http-503", False)])
def test_only_a_block_is_called_one(why, said):
    assert bool(radio.directory_blocked(why)) is said


# --------------------------------------------------------------------------- playlists

@pytest.fixture
def lists(server):  # noqa: F811
    """The test's server, answering `/x.m3u`-like paths with what's put in the dict."""
    files, handler = {}, server.httpd.RequestHandlerClass
    get = handler.do_GET

    def do_GET(self):
        text = files.get(self.path)
        if text is None:
            return get(self)
        server.hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text.encode())
    handler.do_GET = do_GET
    return files


def played(qapp, url):
    """(sound came, what was said) for a station at `url`."""
    p, sound, errors = RadioPlayer(), [], []
    p.audio.connect(sound.append)
    p.error.connect(errors.append)
    try:
        p.play(Station(uuid="u", name="S", url=url))
        assert process_events(qapp, lambda: sound or errors, timeout=20)
        return bool(sound), errors
    finally:
        p.shutdown()


@pytest.mark.parametrize("name, text", [
    ("/play.m3u", "{0}/stream.wav\n{0}/gone\n"),
    ("/play.m3u", "#EXTM3U\r\n#EXTINF:-1,See https://site.example\r\n{0}/stream.wav\r\n"),
    ("/tune.pls?id=1", "[playlist]\nNumberOfEntries=1\nFile1={0}/stream.wav\nTitle1=S\n"),
])
def test_a_station_whose_address_is_a_playlist_plays(qapp, server, lists, monkeypatch,  # noqa: F811
                                                     name, text):
    """The directory lists a few stations by their playlist file: FFmpeg can't open one,
    so they said "This station isn't on the air right now"."""
    on_the_internet(monkeypatch)
    base = server.base.replace("127.0.0.1", "station.example")
    lists[name] = text.format(base)
    assert played(qapp, base + name) == (True, [])
    assert "/gone" not in server.hits


@pytest.mark.parametrize("ip", [LAN, "::1"])
def test_a_playlist_that_leads_home_isnt_followed(qapp, server, lists, monkeypatch,  # noqa: F811
                                                  counted, ip):
    """The address in the list is checked as a station's own is."""
    answers(monkeypatch, ip, only="inside.example")
    lists["/play.m3u"] = "http://inside.example/stream.wav"
    sound, errors = played(qapp, server.base + "/play.m3u")
    assert not sound and len(errors) == 1 and "/stream.wav" not in server.hits
    assert counted and counted[0][:2] == ("radio-station", "name")


@pytest.mark.parametrize("text", [
    "", "nothing here", f"http://{LAN}/admin", "http://localhost/x", "file:///c:/x.mp3",
    "#EXTM3U\n#EXT-X-TARGETDURATION:6\nhttps://cdn.example/1.ts\n",
])
def test_a_playlist_with_nothing_to_follow_is_opened_as_it_was(server, lists, text):  # noqa: F811
    lists["/play.m3u"] = text
    url = server.base + "/play.m3u"
    assert radiostation._look_up(url) == ("", url)


def test_a_playlist_that_never_ends_is_given_up_on(server, lists, monkeypatch):  # noqa: F811
    monkeypatch.setattr(radiostation, "PLAYLIST_BYTES", 4096)
    lists["/play.m3u"] = "x" * 200_000 + f"\n{server.base}/stream.wav"
    url = server.base + "/play.m3u"
    assert radiostation._look_up(url) == ("", url)


def test_through_a_proxy_no_name_is_looked_up_here(server, lists, monkeypatch):  # noqa: F811
    lists["/play.m3u"] = "http://station.example/live"
    monkeypatch.setattr(radiostation, "_name_trouble", lambda h: pytest.fail(h))
    monkeypatch.setattr(net, "active", lambda: True)
    assert radiostation._look_up(server.base + "/play.m3u") == ("", "http://station.example/live")


# --------------------------------------------------------------------------- what's shown

@pytest.mark.parametrize("why, advice", [("home", False), ("tls", False), ("", True)])
def test_a_blocked_list_isnt_told_to_close_the_app(tab, why, advice):  # noqa: F811
    tab._globe_list = []
    tab._make_flat()
    tab._on_failed("globe", radiostation.directory_blocked(why) or radio.directory_unreachable())
    card = tab.flat.oops
    assert card.line.text() and not card.btn_retry.isHidden()
    assert card.what.isHidden() is not advice and card.btn_report.isHidden() is not advice


def test_a_narrow_window_says_it_once_with_a_way_to_try_again(tab, monkeypatch):  # noqa: F811
    """No ↻ there: it said the reason twice and "Press ↻", which wasn't on the screen."""
    tab._globe_list = []
    tab._on_failed("globe", radio.radio_blocked())
    [step] = [f for at, _way, f in tab.fit_steps() if at == 50]
    step(True)
    said = tab.list.empty_text()
    assert said == radio.radio_blocked() and said not in tab.info.text()
    assert "↻" not in said + tab.info.text() and "Try again" in tab.info.text()
    reloads = []
    monkeypatch.setattr(tab.dir, "load_globe",
                        lambda force=False, direct=False: reloads.append(force))
    tab.info.linkActivated.emit("again")
    assert reloads == [True] and not tab._globe_error
    tab._on_failed("globe", radio.radio_blocked())
    step(False)
    assert "↻" in tab.list.empty_text() and "↻" in tab.info.text()
