"""Runs a service module (e.g. live speech recognition) as a separate process.

    app                                   module process
    ---                                   --------------
    listen on 127.0.0.1:<random>
    launch  argv --port P --token T  -->  connect, send hello{token}
    mic tap -> queue -> sender thread -->  audio frames (int16 mono 16 kHz)
    reader thread -> on_event(dict)  <--  status / ready / vad / final / error

`feed()` is called from the audio thread, so it only puts the block on a queue (no
I/O, never waits); a sender thread sleeps on that queue until a block arrives (no
polling: no wake-ups while nothing is sent), drains it, resamples to 16 kHz and writes to the
socket. If the module falls behind, the oldest audio is dropped, never the mic.
A module that sends audio back (b"B", the AI voices add-on) hands it to `on_audio`
on the reader thread.
"""
from __future__ import annotations

import contextlib
import logging
import queue
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from collections.abc import Callable
from typing import Any

import numpy as np
import soxr

from soundboard.speech.realtime import protocol
from soundboard.core.diagnostics import errors
from soundboard.i18n import _, keep_english

log = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 30.0
SEND_TIMEOUT_S = 5.0        # a module that stops reading can't wedge a send forever
QUIT_WAIT_S = 0.5           # stop(): how long "quit" waits for a busy sender
QUEUE_BLOCKS = 400          # ~4 s of 10 ms mic blocks
HELLO_TIMEOUT_S = 5.0       # a connection has this long to say hello
HELLO_MAX = 4096            # bytes: the first frame, before we know who's calling
LOG_TAIL_BYTES = 8192       # a crash: how much of the end of its log is read for the reason
LOG_TAIL_CHARS = 200        # ... and the most of its last line that's shown
MAX_LOG = 1 << 20           # a module's log past this starts again on its next start


def _keeping_logs() -> bool:
    """Settings' "Keep an app log": off, a module's output goes nowhere either."""
    from soundboard.core.diagnostics import applog
    return applog.keeping()
# "2026-01-02 03:04:05,678 ERROR " (the logging prefix the add-ons use): not worth showing
_LOG_PREFIX = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[,.]\d+ [A-Z]+ ")


class ServiceHost:
    def __init__(self, argv: list[str], on_event: Callable[[dict], None],
                 cwd: Path | None = None, log_path: Path | None = None, name: str = "module",
                 env: dict[str, str] | None = None,
                 on_audio: Callable[[bytes], None] | None = None,
                 make_resampler: Callable[[int, int], Any] | None = None,
                 prepare: Callable[[], object] | None = None):
        """`prepare`: slow work to do before the module starts (modules.runtime_step),
        done on a thread, so start() returns at once; `preparing` meanwhile, then a
        "prepared" event. `make_resampler(src, dst)`: a streaming resampler
        (resample_chunk) for the mic -> 16 kHz; default soxr's HQ, which lets its output
        out in ~30 ms lumps (fine for speech recognition; the AI voice uses
        soundboard.speech.ai.resample)."""
        self.argv, self.cwd, self.log_path, self.name = argv, cwd, log_path, name
        self.on_audio, self.make_resampler = on_audio, make_resampler
        self.prepare, self.preparing = prepare, False
        self._life = threading.Lock()   # stop() against a start on the prepare thread
        # None: this process's (soundboard.online.network.net.child_env makes one)
        self.env = env
        self.on_event = on_event
        self._proc: subprocess.Popen | None = None
        self._sock: socket.socket | None = None
        # SimpleQueue: put() never blocks (safe on the audio thread) and the sender's
        # get() sleeps until there's something, so an idle link costs no CPU
        self._q: queue.SimpleQueue[tuple] = queue.SimpleQueue()
        self._stop = threading.Event()
        self._send_lock = threading.Lock()
        self.connected = False
        self.dropped = 0
        self._log_from: int | None = 0
        self._stage = "starting"    # then "loading" (it called) and "running" (it's ready)

    # ------------------------------------------------------------ lifecycle
    def start(self):
        if self._proc is not None or self.preparing:
            return
        self._stop.clear()
        if self.prepare is None:
            self._launch()
            return
        self.preparing = True
        threading.Thread(target=self._prepare_and_launch, args=(self.prepare,),
                         name=f"{self.name}-prepare", daemon=True).start()

    def _prepare_and_launch(self, prepare: Callable[[], object]):
        try:
            prepare()
        except Exception:  # noqa: BLE001 (what's missing shows up as the module's own error)
            log.exception("%s: getting it ready", self.name)
        self.preparing = False
        if self._stop.is_set():       # stopped meanwhile: it never starts
            self._emit_stopped("")
            return
        self.on_event({"type": "prepared"})
        try:
            self._launch()
        except RuntimeError as e:
            self._emit_stopped(e.args[0])

    def _launch(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)            # a stray local caller can't crowd the module out
        srv.settimeout(0.25)
        port, token = srv.getsockname()[1], secrets.token_hex(16)
        out = subprocess.DEVNULL
        self._log_from = None   # (no log this run: an older run's lines are never shown)
        self._stage = "starting"
        try:
            if self.log_path and _keeping_logs():
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                try:   # never grows for good: started again past MAX_LOG
                    fresh = self.log_path.stat().st_size > MAX_LOG
                except OSError:
                    fresh = False
                out = open(self.log_path, "wb" if fresh else "ab")  # noqa: SIM115
                self._log_from = out.tell()   # this run's lines start here
            proc = subprocess.Popen(
                self.argv + ["--port", str(port), "--token", token], cwd=self.cwd, env=self.env,
                stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            srv.close()
            self._count(f"err-{getattr(e, 'winerror', None) or e.errno or 0}")
            raise RuntimeError(_cant_start(self.name, e)) from e
        finally:
            if not isinstance(out, int):   # (DEVNULL is an int)
                out.close()      # the child has its own handle
        log.info("started %s (pid %d): %s", self.name, proc.pid, " ".join(self.argv))
        with self._life:
            stopped = self._stop.is_set()
            if not stopped:
                self._proc = proc
        if stopped:       # stop() came while it was being started, and couldn't see it
            srv.close()
            self._reap(proc, early=True)
            self._emit_stopped("")
            return
        threading.Thread(target=self._serve, args=(srv, token), name=f"{self.name}-reader",
                         daemon=True).start()

    def stop(self):
        """Never blocks (the UI calls it): "quit" is sent, the link closed and a
        module that won't quit killed, all from a background thread. One that isn't ready
        yet is ended straight away: it has nothing to save, and it wouldn't hear "quit".
        Still starting, it calls a port that's closed by now (Windows takes 2 s to say so);
        an AI voice loading, or a speech model downloading, goes on to the end first. Each
        took over 2 s, with its memory, next to the one you may have started since."""
        with self._life:
            self._stop.set()
            s, self._sock = self._sock, None
            p, self._proc = self._proc, None
        early = p is not None and self._stage != "running"
        self.connected = False
        self._drain()
        if s is not None or p is not None:
            threading.Thread(target=self._reap, args=(p, s, early),
                             name=f"{self.name}-reap", daemon=True).start()

    def _reap(self, p: subprocess.Popen | None, s: socket.socket | None = None,
              early: bool = False):
        if early and p is not None:
            with contextlib.suppress(OSError):   # (it may be gone already)
                p.kill()
        if s is not None:
            # after the frame the sender may be in the middle of (it holds the lock;
            # it stops at the next one), so "quit" arrives whole. A sender stuck in a
            # send: no quit, the link is just closed (and the module killed below)
            if not early and self._send_lock.acquire(timeout=QUIT_WAIT_S):
                try:
                    protocol.send_json(s, {"type": "quit"})
                except OSError:
                    pass
                finally:
                    self._send_lock.release()
            try:
                s.close()
            except OSError:
                pass
        if p is None:
            return
        try:
            p.wait(timeout=2)
        except subprocess.TimeoutExpired:
            log.warning("%s didn't quit (%s); killing it", self.name, self._stage)
            self._count("wont-quit")
            p.kill()
            with contextlib.suppress(subprocess.SubprocessError):
                p.wait(timeout=2)

    def _drain(self):
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    # ------------------------------------------------------------ audio thread
    def feed(self, mono: np.ndarray, rate: int):
        """Mic tap (audio thread): hand over a block; never blocks."""
        if self.connected:
            if self._q.qsize() >= QUEUE_BLOCKS:      # nobody's reading: drop the oldest
                try:
                    self._q.get_nowait()
                    self.dropped += 1
                except queue.Empty:
                    pass
            self._q.put((mono.copy(), rate))

    def feed_json(self, obj: dict, early: bool = False):
        """A small message, queued in order with the audio (audio thread: never blocks).
        `early`: one sent before the module has called waits for it, not dropped."""
        if self.connected or (early and not self._stop.is_set()):
            self._q.put((obj, -1))

    # ------------------------------------------------------------ threads
    def send_json(self, obj: dict, wait: float = -1):
        """Send a message now; with `wait` (seconds) give up if the sender is stuck.
        Not from the UI thread: it waits on the sender's lock (feed_json instead)."""
        s = self._sock
        if s is None or not self._send_lock.acquire(timeout=wait):
            return
        try:
            protocol.send_json(s, obj)
        except OSError:
            pass
        finally:
            self._send_lock.release()

    def _serve(self, srv: socket.socket, token: str):
        # any local process can connect to the port, so a connection that fails the
        # handshake is dropped and the wait goes on: only the module's own counts
        deadline = time.monotonic() + CONNECT_TIMEOUT_S
        conn, hello, rejected = None, {}, 0
        try:
            while conn is None:
                if self._stop.is_set() or not self.running:
                    code = None if self._proc is None else self._proc.poll()
                    # it may have called, said why it's giving up and quit before this
                    # thread looked (a busy or short-of-memory PC): hear it out first
                    late = None if code is None else _late_call(srv, token)
                    if late is not None:
                        conn, hello = late
                        break
                    reason = tail = ""
                    if code is not None:
                        reason = _never_connected(self.name, bool(rejected), code)
                        tail = self._log_tail()   # what it printed as it died (a
                        self._count(_exit_word(code))   # traceback's last line)
                    self._emit_stopped(reason, tail)
                    return
                if time.monotonic() > deadline:
                    self._count("no-call")
                    self._emit_stopped(_never_connected(self.name, bool(rejected)))
                    self.stop()
                    return
                try:
                    c, _addr = srv.accept()
                except TimeoutError:
                    continue
                hello = _handshake(c, token, max(0.5, min(HELLO_TIMEOUT_S,
                                                          deadline - time.monotonic())))
                if hello is None:
                    rejected += 1
                    log.warning("%s: dropped a connection that failed the handshake", self.name)
                    c.close()
                else:
                    conn = c
        finally:
            srv.close()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(None)
        _send_timeout(conn, SEND_TIMEOUT_S)
        self._sock = conn
        self.connected = True
        self._stage = "loading"
        assert hello is not None   # conn is only set with a good hello
        self.on_event(hello)
        threading.Thread(target=self._send_audio, args=(conn,), name=f"{self.name}-sender",
                         daemon=True).start()
        reason, tail, dropped, said_why = "", "", "", False
        try:
            while not self._stop.is_set():
                msg = protocol.recv(conn)
                if msg is None:
                    break
                if msg[0] == protocol.JSON:
                    ev = protocol.decode_json(msg[1])
                    if ev.get("type") == "ready":
                        self._stage = "running"
                    elif ev.get("type") == "error":
                        self._count(str(ev.get("why") or "said-why"))
                        # (once it runs, an error is about one sentence: it carries on)
                        said_why = said_why or self._stage == "loading"
                    self.on_event(ev)
                elif msg[0] == protocol.VOICE and self.on_audio is not None:
                    self.on_audio(msg[1])
        except ConnectionError as e:
            # how Windows ends the link of a module that crashed or was killed: its exit
            # code says more (below) than "The connection was dropped"
            dropped = errors.plain(e)
        except Exception as e:  # noqa: BLE001
            # anything (a JSON message nested too deep: RecursionError) ends the
            # session with "stopped", so the UI never stays on "listening", mic muted
            if not self._stop.is_set():
                reason = errors.plain(e)
        self.connected = False
        if not self._stop.is_set():
            # it hung up on us: a crash (it didn't say why) gets its log's last line
            code = _exit_code(self._proc, 0.5)
            if not said_why:
                self._count(_exit_word(code))
            if not reason and not said_why:
                reason = dropped
                if code:
                    reason = keep_english(lambda: _("{name} stopped (code {code})",
                                                    name=self.name, code=code))
                    tail = self._log_tail()
            self.stop()         # make sure the process goes too
        self._emit_stopped(reason, tail)

    def _log_tail(self) -> str:
        """": <the last line this run wrote to its log>", or "" (no log, nothing new, or it
        was only saying how it's getting on: killed or crashed without a word)."""
        if not self.log_path or self._log_from is None:
            return ""
        try:
            with open(self.log_path, "rb") as f:
                f.seek(max(self._log_from, f.seek(0, 2) - LOG_TAIL_BYTES))
                lines = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return ""
        for line in reversed(lines):
            if (m := _LOG_PREFIX.match(line)) and m[0].endswith(" INFO "):
                return ""
            line = _LOG_PREFIX.sub("", line).strip()
            if line:
                return ": " + (line if len(line) <= LOG_TAIL_CHARS
                               else line[:LOG_TAIL_CHARS - 1] + "…")
        return ""

    def _count(self, why: str):
        """Count a helper that ended or failed without being asked to: which add-on, how far
        it had got and `why` as one word (its exit code, `no-call`, `wont-quit`, or the
        helper's own word for an error it told us about), never the message."""
        from soundboard.core.reports import usage
        tag = usage.addon_tag(self.name)
        usage.failed("helper", tag, self._stage, why if tag != "other" else "other")

    def _emit_stopped(self, reason: str, tail: str = ""):
        """`reason` is shown (the log gets its English); `tail`: _log_tail's, as it is."""
        if reason:
            log.warning("%s: %s%s", self.name, getattr(reason, "english", reason), tail)
        self.on_event({"type": "stopped", "text": reason + tail})

    def _send_audio(self, conn: socket.socket):
        rs: Any = None
        rs_rate = 0
        while self.connected and not self._stop.is_set():
            try:
                blocks = [self._q.get(timeout=0.25)]      # wakes as soon as a block is put
            except queue.Empty:
                continue                                  # (looks at connected / stop again)
            while True:
                try:
                    blocks.append(self._q.get_nowait())
                except queue.Empty:
                    break
            for x, rate in blocks:
                if self._stop.is_set():     # stop(): its "quit" goes next, nothing after
                    return
                if rate < 0:            # feed_json
                    try:
                        with self._send_lock:
                            protocol.send_json(conn, x)
                    except OSError:
                        return
                    continue
                if rate != rs_rate:
                    rs = (self.make_resampler(rate, protocol.AUDIO_RATE) if self.make_resampler
                          else soxr.ResampleStream(rate, protocol.AUDIO_RATE, 1,
                                                   dtype="float32", quality="HQ"))
                    rs_rate = rate
                y = x if rate == protocol.AUDIO_RATE else rs.resample_chunk(x)
                pcm = np.clip(np.rint(y * 32767), -32768, 32767).astype("<i2").tobytes()
                try:
                    with self._send_lock:
                        protocol.send(conn, protocol.AUDIO, pcm)
                except OSError:
                    return


def _handshake(conn: socket.socket, token: str, timeout: float) -> dict | None:
    """The hello message if `conn` opened with one carrying `token`, else None. Before
    that it's an unknown caller: a small first frame only, and not much time: all of it
    within `timeout` (a byte every few seconds kept a per-recv timeout from running out,
    and the helper waited behind that caller for hours)."""
    end = time.monotonic() + timeout
    try:
        head = _exact_by(conn, protocol._HEAD.size, end)
        if head is None:
            return None
        kind, n = protocol._HEAD.unpack(head)
        if kind != protocol.JSON or n > HELLO_MAX:
            return None
        payload = _exact_by(conn, n, end) if n else b""
        hello = protocol.decode_json(payload) if payload is not None else {}
    except Exception:  # noqa: BLE001
        # any bad hello (a dropped socket, junk, JSON nested too deep: RecursionError)
        # is just a rejected caller; it mustn't end the serving thread
        return None
    if hello.get("type") != "hello" or not secrets.compare_digest(
            str(hello.get("token", "")).encode(), token.encode()):
        return None
    return hello


def _exact_by(conn: socket.socket, n: int, end: float) -> bytes | None:
    """protocol._exact, done by time.monotonic() `end` (raises TimeoutError past it)."""
    buf = bytearray()
    while len(buf) < n:
        left = end - time.monotonic()
        if left <= 0:
            raise TimeoutError("the hello took too long")
        conn.settimeout(left)
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def _cant_start(name: str, e: OSError) -> str:
    return keep_english(lambda: _("couldn't start {name}: {error}", name=name,
                                  error=errors.plain(e)))


def _never_connected(name: str, rejected: bool, code: int | None = None) -> str:
    """Why a helper never got as far as talking to us; `code`: its exit code, if it quit."""
    if code is None:
        return keep_english(lambda: _("{name} failed the handshake", name=name) if rejected
                            else _("{name} didn't connect", name=name))
    return keep_english(lambda: _("{name} failed the handshake (exited, code {code})",
                                  name=name, code=code) if rejected
                        else _("{name} exited before connecting (code {code})",
                               name=name, code=code))


def _exit_code(p: subprocess.Popen | None, wait: float) -> int | None:
    """Its exit code once it has quit (waiting up to `wait` s), else None."""
    if p is None:
        return None
    try:
        return p.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        return None


def _exit_word(code: int | None) -> str:
    """How a helper ended, for the count: `exit-3221225501` (0xC000001D: a CPU without an
    instruction it uses), or `hung-up` when it closed the link and is still there."""
    return "hung-up" if code is None else f"exit-{code & 0xFFFFFFFF}"


def _late_call(srv: socket.socket, token: str) -> tuple[socket.socket, dict] | None:
    """A connection the module made before it exited, still waiting to be accepted
    (its hello and last messages are buffered in it), or None."""
    srv.settimeout(0)
    for _i in range(16):         # the backlog is small; strangers are dropped
        try:
            c, _addr = srv.accept()
        except OSError:          # nobody left waiting
            return None
        hello = _handshake(c, token, 0.5)
        if hello is not None:
            return c, hello
        c.close()
    return None


def _send_timeout(sock: socket.socket, seconds: float):
    """A timeout on sends only (reads stay blocking: the reader waits as long as it
    takes for the module to say something)."""
    try:
        if sys.platform == "win32":
            val = int(seconds * 1000)                          # a DWORD of milliseconds
        else:
            val = struct.pack("ll", int(seconds), int(seconds % 1 * 1e6))   # a timeval
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, val)
    except OSError as e:
        log.warning("couldn't set a send timeout: %s", e)
