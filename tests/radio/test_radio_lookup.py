"""A station's name looked up before it plays: what a VPN app, an IPv6-only connection, an ad
blocker or no internet answers, what's said then, and that it's counted once with why."""
import socket

import pytest

from conftest import process_events
from soundboard.core.reports import usage
from soundboard.features.radio import radio, radiostation
from soundboard.features.radio.radio import RadioDirectory, RadioPlayer, Station
from soundboard.online.network import net, netconnect
from test_radio import dead_base, server  # noqa: F401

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
    answers(monkeypatch, ip, only="station.example")
    real, dialled = socket.create_connection, []

    def dial(at, *a, **k):
        if at[0] == ip:
            dialled.append(at[0])
            at = ("127.0.0.1", at[1])
        return real(at, *a, **k)
    monkeypatch.setattr(socket, "create_connection", dial)
    net.configure(net.DIRECT)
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
