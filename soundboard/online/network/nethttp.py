"""urllib for soundboard.online.network.net: urlopen() over connect(), each response counted in
the activity list, TLS, redirects that may not lead home, capped reads, and a few idle
connections kept for the next GET to the same site (_Pool)."""
from __future__ import annotations

import hashlib
import http.client
import select
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import weakref
from collections.abc import Callable
from typing import TYPE_CHECKING

from soundboard.core.diagnostics import errors
from soundboard.online.network import netlog
from soundboard.i18n import _
from soundboard.online.network import netconfig
from soundboard.online.network.netconfig import (FeatureOff, HOME_OK, ProxyError, _failed, allowed,
                                                 check, is_loopback, known, off_message)
from soundboard.online.network.netconnect import _open, _timeout, _track_live


class _Counted:
    """A response's file, counting what's read into its activity entry. `stale` says
    why the connection mustn't carry on (the setting changed, or its switch went off)
    and makes every read raise ProxyError from then on."""

    def __init__(self, fp, entry: netlog.Entry, stale: Callable[[], str] | None = None,
                 close_entry: bool = True):
        self._fp, self._entry, self._stale = fp, entry, stale
        self._close_entry = close_entry   # False: the (kept) connection closes it

    def _guard(self):
        why = self._stale() if self._stale is not None else ""
        if why:
            raise _failed(why)

    def _do(self, fn, *a):
        self._guard()
        try:
            data = fn(*a)
        except (OSError, ValueError):   # e.g. cut off by _drop_live
            self._guard()
            raise
        self._guard()
        return data

    def _count(self, data):
        if data:
            self._entry.add_received(len(data))
        return data

    def read(self, *a):
        return self._count(self._do(self._fp.read, *a))

    def read1(self, *a):
        return self._count(self._do(self._fp.read1, *a))

    def readline(self, *a):
        return self._count(self._do(self._fp.readline, *a))

    def readinto(self, b):
        n = self._do(self._fp.readinto, b)
        if n:
            self._entry.add_received(n)
        return n

    def close(self):
        self._fp.close()
        if self._close_entry:
            self._entry.closed()

    def __getattr__(self, name):
        return getattr(self._fp, name)


class _Response(http.client.HTTPResponse):
    """`done(clean)` (a kept connection's) runs once the response is closed: clean when
    it was read to its very end and the connection may carry the next request."""
    _ended = False   # a chunked body's last chunk and trailer were read

    def __init__(self, sock, *a, entry: netlog.Entry | None = None,
                 stale: Callable[[], str] | None = None,
                 done: Callable[[bool], None] | None = None, **kw):
        super().__init__(sock, *a, **kw)
        self._done = done
        if entry is not None:   # (a file-like wrapper, as http.client reads it)
            self.fp = _Counted(self.fp, entry, stale,   # pyright: ignore[reportAttributeAccessIssue]
                               close_entry=done is None)

    def _read_and_discard_trailer(self):
        # http.client's, noting whether the body really ended (not cut off)
        while True:
            line = self.fp.readline(http.client._MAXLINE + 1)   # pyright: ignore[reportAttributeAccessIssue, reportOptionalMemberAccess]
            if len(line) > http.client._MAXLINE:   # pyright: ignore[reportAttributeAccessIssue]
                raise http.client.LineTooLong("trailer line")
            if line in (b"\r\n", b"\n"):
                self._ended = True
                break
            if not line:
                break

    def _close_conn(self):
        clean = not self.will_close and (self.length == 0 or self._ended)
        try:
            super()._close_conn()   # pyright: ignore[reportAttributeAccessIssue]
        finally:
            done, self._done = self._done, None
            if done is not None:
                done(clean)


# _Logged is mixed into HTTP(S)Connection: type checked as one
_LoggedBase = http.client.HTTPConnection if TYPE_CHECKING else object


class _Logged(_LoggedBase):
    """An http.client connection that adds its requests, answers and bytes to its
    activity entry (netlog)."""
    entry: netlog.Entry | None = None
    answered = False   # a response has the entry now: its close() closes it
    asking = ("", "")  # the request line: put before the (lazy) connect
    gen = -1           # the Connection setting's generation() it connected under
    feature = ""
    pool_key: tuple | None = None   # set: kept for the next GET when its answer ends clean
    out = False        # a kept connection's response is still being read
    asked = 0          # requests sent on it

    def __init__(self, *a, feature: str = "", direct: bool = False, **kw):
        super().__init__(*a, **kw)
        self.feature, self.direct = feature, direct

    def _dial(self):
        """connect()'s socket and activity entry, the way the Connection setting says."""
        self.gen = netconfig._generation
        return _open(self.host, self.port, _timeout(self.timeout), feature=self.feature,
                     direct=self.direct, away=self.feature not in HOME_OK)

    def _stale(self) -> str:
        """Why this connection mustn't carry on, or "": its switch went off, or the
        Connection setting changed since it connected (it goes the old way). A
        connection on this PC isn't routed, so it's never stale."""
        if is_loopback(self.host):
            return ""
        if not allowed(self.feature):
            return off_message(self.feature)
        if self.gen != netconfig._generation:
            return _("Stopped: the connection setting changed while this was "
                     "downloading, so it didn't carry on the old way. Try again.")
        return ""

    def putrequest(self, method, url, *a, **kw):
        self.asking = (method, url)
        self.asked += 1
        if self.entry is not None:
            self.entry.request(method, url)
        return super().putrequest(method, url, *a, **kw)

    def _opened(self, entry: netlog.Entry):
        self.entry = entry
        if self.asking[0]:
            entry.request(*self.asking)
        if self.sock is not None and not is_loopback(self.host):
            _track_live(self.sock, self.feature)

    def send(self, data):
        super().send(data)   # connects first, if it hasn't yet
        if self.entry is not None and isinstance(data, bytes | bytearray | memoryview):
            self.entry.add_sent(len(data))

    def getresponse(self):
        entry = self.entry
        done = self._released if self.pool_key is not None else None
        def make(sock, *a, **kw):
            return _Response(sock, *a, entry=entry, stale=self._stale, done=done, **kw)
        # a factory, not the class: http.client only calls it
        self.response_class = make   # pyright: ignore[reportAttributeAccessIssue]
        self.out = done is not None
        r = super().getresponse()
        self.answered = True
        if entry is not None:
            entry.response(r.status, r.reason)
        return r

    def close(self):
        super().close()
        if self.entry is not None and (not self.answered
                                       or self.pool_key is not None and not self.out):
            self.entry.closed()   # no response will close it (a kept one never does)

    def _released(self, clean: bool):
        """A kept connection's response closed: back to the pool when it ended clean
        and nothing says stop, else closed."""
        self.out = False
        key = self.pool_key
        if (clean and key is not None and self.sock is not None
                and self.asked < netlog.MAX_REQUESTS and not self._stale()):
            _pool.put(key, self)
        else:
            self.close()


class _HTTPConnection(_Logged, http.client.HTTPConnection):
    def connect(self):
        self.sock, entry = self._dial()
        self._opened(entry)


class _HTTPSConnection(_Logged, http.client.HTTPSConnection):
    def connect(self):
        ctx = self._context   # pyright: ignore[reportAttributeAccessIssue]
        try:
            self._handshake(ctx)
        except ssl.SSLCertVerificationError as exc:
            if sys.platform != "win32" or self._stale():
                raise
            if exc.verify_code == 20 and ctx in _shared:
                # A fresh Windows adds a root the first time its own networking
                # needs one; the shared context read the store up to TLS_KEEP_S ago,
                # so it can lack a root Windows has since added (a language's voice
                # failed "secure connection" until the app was restarted). Read the
                # store again, once, and try again with Windows' own roots.
                fresh = _tls_context(renew=True)
                if fresh is not ctx:
                    self._context = fresh   # pyright: ignore[reportAttributeAccessIssue]
                    try:
                        self._handshake(fresh)
                        return
                    except ssl.SSLCertVerificationError as again:
                        if self._stale():
                            raise
                        exc = again
            # Windows' intermediate cache can contain an expired copy of the CA
            # the server just sent (10), or a fresh Windows hasn't fetched the
            # site's root yet (20: Windows adds roots the first time its own
            # networking needs one; OpenSSL only reads the store). Try the server's
            # chain against the bundled public roots before sending HTTP.
            # Only the named public services may use the bundled public roots.
            if exc.verify_code not in _ROOTS_RETRY or not _public_host(self.feature, self.host):
                raise exc from None
            self._handshake(_community_tls_context())

    def _handshake(self, ctx: ssl.SSLContext):
        sock, entry = self._dial()
        self.sock = sock
        self._opened(entry)
        try:
            self.sock = ctx.wrap_socket(sock, server_hostname=self.host)
        except BaseException as e:
            sock.close()
            assert self.entry is not None   # _opened set it
            self.entry.failed(f"secure connection failed ({errors.plain(e)})")
            raise
        if not is_loopback(self.host):
            _track_live(self.sock, self.feature)   # the TLS socket now (sock is detached)
        assert self.entry is not None   # _opened set it
        self.entry.set_tls(_tls_text(self.sock))


def _tls_text(sock: ssl.SSLSocket) -> str:
    """The TLS version, cipher and certificate, in a line."""
    out = f"{sock.version() or 'TLS'}, {(sock.cipher() or ('?',))[0]}"
    try:
        cert = sock.getpeercert() or {}
    except ValueError:
        return out

    def name(part, key):
        return next((v for rdn in cert.get(part, ()) for k, v in rdn if k == key), "")
    subject = name("subject", "commonName")
    issuer = name("issuer", "organizationName") or name("issuer", "commonName")
    if subject:
        out += f"; certificate for {subject}"
    if issuer:
        out += f", issued by {issuer}"
    return out


POOL_IDLE_S = 20.0     # an idle kept connection is closed after this long
POOL_PER_SITE = 2      # idle connections kept per site (and feature, and route)
POOL_MAX = 8           # idle connections kept in all
_POOLED = ("GET", "HEAD")   # only these reuse a connection (safe to send again)
# a kept connection the site closed meanwhile: the request is sent again on a new one
_GONE = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
         http.client.RemoteDisconnected)


class _Pool:
    """Idle connections kept for the next GET to the same site: no new TCP, TLS and
    (through Tor or a proxy) route set-up for each request of a run (store pages, a
    pack's links). Keyed by the site, feature, route choice, TLS settings and the
    Connection setting's generation, so a kept one never carries a request another
    way than a new one would; one whose switch went off, whose setting changed, or
    that the site closed or sent anything on meanwhile is closed, never used."""

    def __init__(self):
        self._idle: dict[tuple, list[tuple[_Logged, float]]] = {}
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None

    def take(self, key: tuple) -> _Logged | None:
        while True:
            with self._lock:
                kept = self._idle.get(key)
                if not kept:
                    return None
                conn, at = kept.pop()
                if not kept:
                    del self._idle[key]
            if (0 <= time.monotonic() - at < POOL_IDLE_S and _usable(conn)
                    and not conn._stale()):
                return conn
            conn.close()

    def put(self, key: tuple, conn: _Logged):
        drop: list[_Logged] = []
        with self._lock:
            kept = self._idle.setdefault(key, [])
            kept.append((conn, time.monotonic()))
            if len(kept) > POOL_PER_SITE:
                drop.append(kept.pop(0)[0])
            while sum(map(len, self._idle.values())) > POOL_MAX:
                oldest = min(self._idle, key=lambda k: self._idle[k][0][1])
                drop.append(self._idle[oldest].pop(0)[0])
                if not self._idle[oldest]:
                    del self._idle[oldest]
            if self._timer is None:
                self._timer = threading.Timer(POOL_IDLE_S, self._sweep)
                self._timer.daemon = True
                self._timer.start()
        for c in drop:
            c.close()

    def _sweep(self):
        """Close what's been idle POOL_IDLE_S (or went stale), so no connection is left
        open, and in the activity list, long after the last request."""
        now = time.monotonic()
        drop: list[_Logged] = []
        with self._lock:
            self._timer = None
            for key in list(self._idle):
                keep = []
                for conn, at in self._idle[key]:
                    if 0 <= now - at < POOL_IDLE_S and not conn._stale():
                        keep.append((conn, at))
                    else:
                        drop.append(conn)
                if keep:
                    self._idle[key] = keep
                else:
                    del self._idle[key]
            if self._idle:
                self._timer = threading.Timer(POOL_IDLE_S / 2, self._sweep)
                self._timer.daemon = True
                self._timer.start()
        for c in drop:
            c.close()

    def clear(self):
        with self._lock:
            conns = [c for kept in self._idle.values() for c, _at in kept]
            self._idle.clear()
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        for c in conns:
            c.close()


_pool = _Pool()


def _usable(conn: _Logged) -> bool:
    """An idle connection is still open and quiet: nothing to read on it (the site
    closing it, or cut off by _drop_live, reads as readable)."""
    sock = conn.sock
    if sock is None:
        return False
    try:
        if isinstance(sock, ssl.SSLSocket) and sock.pending():
            return False
        readable, _w, _x = select.select([sock], [], [], 0)
        return not readable
    except (OSError, ValueError):
        return False


def _open_kept(handler: urllib.request.AbstractHTTPHandler, http_class, req, **kw):
    """urllib's do_open for a GET / HEAD, on a kept connection to the same site when
    there's one (sent again on a new connection if the site closed it meanwhile), and
    without "Connection: close", so the connection can be kept for the next one."""
    method = req.get_method()
    if method not in _POOLED or req.data is not None or req._tunnel_host:
        return handler.do_open(http_class, req, **kw)
    host = req.host
    if not host:
        raise urllib.error.URLError("no host given")
    key = (http_class, host, kw.get("feature"), kw.get("direct"), id(kw.get("context")),
           netconfig._generation)
    headers = dict(req.unredirected_hdrs)
    headers.update({k: v for k, v in req.headers.items() if k not in headers})
    headers = {name.title(): val for name, val in headers.items()}
    while True:
        conn = _pool.take(key)
        kept = conn is not None
        if conn is None:
            conn = http_class(host, timeout=req.timeout, **kw)
            conn.pool_key = key
        else:
            conn.timeout = req.timeout
            assert conn.sock is not None   # _usable checked
            conn.sock.settimeout(_timeout(req.timeout))
        # (as urllib's: a sending error comes as URLError, the answer's as it is; only
        # a kept connection is tried again, on a new one)
        try:
            try:
                conn.request(method, req.selector, None, headers)
            except OSError as err:   # e.g. a timeout
                if kept and isinstance(err, _GONE):
                    conn.close()
                    continue
                raise urllib.error.URLError(err) from err
            try:
                r = conn.getresponse()
            except _GONE:
                if kept:
                    conn.close()
                    continue
                raise
        except BaseException:
            conn.close()
            raise
        r.url = req.get_full_url()
        r.msg = r.reason   # pyright: ignore[reportAttributeAccessIssue]  (as urllib's: clients read the reason there)
        return r


class _HTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, feature: str, direct: bool = False):
        super().__init__()
        self.feature, self.direct = feature, direct

    def http_open(self, req):
        return _open_kept(self, _HTTPConnection, req, feature=self.feature,
                          direct=self.direct)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, feature: str, context, direct: bool = False):
        super().__init__(context=context)
        self.feature, self.direct = feature, direct

    def https_open(self, req):
        return _open_kept(self, _HTTPSConnection, req,
                          context=self._context,   # pyright: ignore[reportAttributeAccessIssue]
                          feature=self.feature, direct=self.direct)


TLS_KEEP_S = 3600   # the shared TLS context is made again after this long
TLS_RENEW_S = 30    # and after a "root not found", if it's at least this old
_tls: tuple[ssl.SSLContext | None, float] = (None, 0.0)   # (context, made at)
_shared: weakref.WeakSet[ssl.SSLContext] = weakref.WeakSet()   # every one made
_tls_lock = threading.Lock()


# Which certificate errors the public services below retry with the bundled roots:
# 10 an expired intermediate Windows cached, 20 a root Windows hasn't fetched yet.
# Anything else (another host's certificate, one a program on the way made) is refused.
_ROOTS_RETRY = (10, 20)
_GITHUB = ("api.github.com", "github.com",
           "release-assets.githubusercontent.com", "objects.githubusercontent.com")
_GITHUB_RAW = "raw.githubusercontent.com"
# What the app itself asks or downloads, by feature: fixed hosts, and where they send a download on
# to (".x" = any host under x). Never a site whose address comes from the user.
_DOWNLOAD_HOSTS: dict[str, tuple[str, ...]] = {
    "app_update": _GITHUB,
    "addons": (*_GITHUB, "api.nuget.org"),
    "sound_packs": (*_GITHUB, _GITHUB_RAW),
    "ytdlp_update": (_GITHUB_RAW, "pypi.org", "files.pythonhosted.org"),
    "ffmpeg_download": (*_GITHUB, "www.gyan.dev"),
    "tor_download": ("dist.torproject.org", "archive.torproject.org"),
    "voices": (*_GITHUB, _GITHUB_RAW, "onionalien.com", "argos-net.com",
               "huggingface.co", ".hf.co"),
    "twitch": ("id.twitch.tv", "api.twitch.tv", "eventsub.wss.twitch.tv"),
    # the station list only (radiostation.API_BASES): a station's own address is anyone's
    "radio": ("all.api.radio-browser.info", "fi1.api.radio-browser.info",
              "de1.api.radio-browser.info"),
    # Community's sites (online/services/sites.py). A link you paste carries its own site's
    # key ("sounds_web.other"), so it never comes under these
    "sounds_web": ("api.openverse.org", "cdn.freesound.org", "soundbible.com"),
    "sounds_web.myinstants": ("www.myinstants.com",),
}


def _public_host(feature: str, host: str) -> bool:
    """Whether `host` is one of `feature`'s own public services, which may be checked
    against the bundled roots. Downloads never are through a proxy or Tor."""
    if feature in _DOWNLOAD_HOSTS:
        return not netconfig.active() and any(
            host == h or h.startswith(".") and host.endswith(h)
            for h in _DOWNLOAD_HOSTS[feature])
    return host in _service_hosts(feature)


def _service_hosts(feature: str) -> set[str]:
    """The hosts of the services `feature` talks to (never a user-typed server)."""
    if feature == "sound_store":
        from soundboard.online.services import store
        urls = [store.BASE]
    elif feature == "usage_stats":
        from soundboard.core.reports import usage
        from soundboard.online.services import micreport
        urls = [usage.ENDPOINT, micreport.URL]
    elif feature == "message":
        from soundboard.online.services import messages
        urls = [messages.URL]
    elif feature == "voice_servers":
        from soundboard.online.services import aichat   # the AI services Create a voice asks
        urls = [s.url for s in aichat.SERVICES]
    else:
        urls = []
    return {urllib.parse.urlsplit(u).hostname or "" for u in urls}


def _community_tls_context() -> ssl.SSLContext:
    import certifi
    # Some Windows installations trust the service through an intermediate
    # without its public root installed. Include the bundled Mozilla roots.
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2   # already the default
    # Match ssl.load_default_certs' server-auth purpose filter, omitting the
    # intermediate ("CA") store. The peer must still chain to a trusted root.
    purpose = ssl.Purpose.SERVER_AUTH.oid
    roots = b"".join(cert for cert, encoding, trust in ssl.enum_certificates("ROOT")
                     if encoding == "x509_asn" and
                     (trust is True or isinstance(trust, set) and purpose in trust))
    if roots:
        ctx.load_verify_locations(cadata=roots)
    ctx.set_alpn_protocols(["http/1.1"])
    ctx.post_handshake_auth = True
    return ctx


def _tls_context(renew: bool = False) -> ssl.SSLContext:
    """The TLS settings stock urllib uses (http.client._create_https_context): ALPN
    http/1.1 and post-handshake auth on top of the defaults. Without them the
    handshake looks different, and Cloudflare (in front of Myinstants) answered every
    search with 403 though the request itself was the same.

    One context for every request, made again after TLS_KEEP_S (so a certificate
    Windows adds is picked up): making one reads Windows' certificate store, ~20 ms of
    CPU on a fast PC, and it was made for every request (ten downloads, a search).
    `renew`: a handshake found no root for the site, so make it again now if it's
    TLS_RENEW_S old (Windows may have added that root since)."""
    global _tls
    with _tls_lock:
        ctx, at = _tls
        now = time.monotonic()
        if (ctx is None or not 0 <= now - at < TLS_KEEP_S
                or renew and now - at >= TLS_RENEW_S):
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2   # already the default
            ctx.set_alpn_protocols(["http/1.1"])
            ctx.post_handshake_auth = True
            _tls = (ctx, now)
            _shared.add(ctx)
        return ctx


def _port(u: urllib.parse.SplitResult) -> int:
    """A URL's port (443 / 80 by default), or 0 when it isn't a number."""
    try:
        return u.port or (443 if u.scheme.lower() == "https" else 80)
    except ValueError:
        return 0


def _refuse_home(feature: str, u: urllib.parse.SplitResult) -> ProxyError:
    """The error (logged, and kept for explain()) for a request to this PC or the
    home network that `feature` may not make."""
    host = (u.hostname or "").strip("[]")
    why = _("Not connecting to {host}: it's on this PC or your home network", host=host)
    port = _port(u)
    netlog.blocked(feature, host, port, why)
    return _failed(why)


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    """A site's redirect never leads into this PC or the home network (except for
    HOME_OK features), and one to this PC is still checked against the switches:
    connect() lets loopback through unchecked only because the caller named it."""

    def __init__(self, feature: str):
        super().__init__()
        self.feature = feature

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        host = u.hostname or ""
        if netrelay._local_target(host):
            if self.feature not in HOME_OK:
                raise _refuse_home(self.feature, u)
            check(self.feature)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        old = urllib.parse.urlsplit(req.full_url)
        if new is not None and (old.scheme, old.hostname, old.port) != (u.scheme, host, u.port):
            # a key (a voice server's Bearer) or cookie is for the site it was given to:
            # never sent on to another one, nor over plain http after https
            for name in ("Authorization", "Cookie", "Proxy-Authorization"):
                new.headers.pop(name.capitalize(), None)
                new.unredirected_hdrs.pop(name.capitalize(), None)
        return new


def _opener(feature: str, direct: bool = False) -> urllib.request.OpenerDirector:
    """http / https only, connections made by connect() for `feature`: no ftp:// or
    file:// handler, and environment proxies are ignored (they point at the relay, and
    a redirect can't step around the setting, or into this PC / the home network)."""
    o = urllib.request.OpenerDirector()
    for h in (urllib.request.UnknownHandler(), _HTTPHandler(feature, direct),
              _HTTPSHandler(feature, _tls_context(), direct),
              urllib.request.HTTPDefaultErrorHandler(), _RedirectHandler(feature),
              urllib.request.HTTPErrorProcessor()):
        o.add_handler(h)
    return o


def urlopen(req, timeout: float = 30, feature: str | None = None, direct: bool = False):
    """urllib.request.urlopen for `feature` (a key of FEATURES), the way the Connection
    setting says. Raises FeatureOff, before anything is looked up, when that's switched
    off or no feature is named (a URL on this PC is always allowed). Any other address
    on the home network (192.168.x, .lan…) is refused, except for HOME_OK features,
    and so is a redirect into this PC or the home network. `direct` connects
    straight to the site whatever the Connection setting (the switches still hold):
    only for a click on "Try this one without Tor" (the user's own choice for that one
    request). Going direct, a name that leads into this PC / the home network
    (looked up once, connected to the checked address) is refused too."""
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    if urllib.parse.urlsplit(url).scheme.lower() == "file":   # a file on this PC
        o = urllib.request.OpenerDirector()
        o.add_handler(urllib.request.FileHandler())
        return o.open(req, timeout=timeout)
    u = urllib.parse.urlsplit(url)
    if not known(feature) or not is_loopback(u.hostname or ""):
        try:
            check(feature)
        except FeatureOff as e:
            port = _port(u)
            netlog.blocked(feature, u.hostname or "", port, str(e))
            raise
    assert feature is not None   # check() raised for None
    if (feature not in HOME_OK and not is_loopback(u.hostname or "")
            and netrelay._local_target(u.hostname or "")):
        raise _refuse_home(feature, u)
    try:
        return _opener(feature, direct).open(req, timeout=timeout)
    except urllib.error.URLError as e:
        if isinstance(e.reason, FeatureOff):   # a redirect to somewhere switched off
            raise e.reason from None
        raise


class TooBig(Exception):
    """A download is bigger than its cap: ``listed`` is the size its Content-Length
    gave when that's what said so, 0 when the bytes themselves kept going past it.
    Not an OSError, so callers' network-error handling doesn't swallow it."""

    def __init__(self, listed: int = 0):
        super().__init__(f"over the size cap ({listed or 'kept going'})")
        self.listed = listed


def content_length(headers) -> int:
    """Content-Length as a number; 0 (unknown) when it's missing or isn't one."""
    try:
        return max(int(str(headers.get("Content-Length") or 0).strip()), 0)
    except ValueError:
        return 0


def read_capped(r, out, max_bytes: int, *, chunk: int = 1 << 16, total: int = 0,
                progress: Callable[[int, int], object] | None = None,
                check: Callable[[], object] | None = None) -> str:
    """Copy the response ``r`` into the file ``out``, never more than ``max_bytes``;
    returns the SHA-256 (hex) of what was written. Raises TooBig before reading when
    its Content-Length (or the ``total`` given) is over the cap, and as soon as the
    bytes pass it, so a bad mirror can't fill the disk. ``check`` runs before each
    chunk (raise from it to stop: cancelled, switched off); ``progress(done, total)``
    after. The caller deletes the partial file."""
    total = content_length(r.headers) or total
    if total > max_bytes:
        raise TooBig(total)
    h = hashlib.sha256()
    done = 0
    while data := r.read(chunk):
        if check is not None:
            check()
        done += len(data)
        if done > max_bytes:
            raise TooBig()
        h.update(data)
        out.write(data)
        if progress is not None:
            progress(done, total)
    return h.hexdigest()


# imported last: they import this module
from soundboard.online.network import netrelay  # noqa: E402
