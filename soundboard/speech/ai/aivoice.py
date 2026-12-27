"""AI voices: your mic turned into a character voice by the ai-voices add-on.

    mic ─ VoiceChain ─ VoiceSource.process ─ talk gate ─ ServiceHost.feed ──(16 kHz)──> helper
                         ^                                                               │
                         └── ring <─ reader thread: soxr 24 kHz -> mic rate <──(b"B")───┘

`VoiceSource.process()` runs on the audio thread: no locks, no I/O. It hands your
mic to the helper only while you talk (a level gate with 200 ms of pre-roll, so
the first sounds aren't clipped), and plays what comes back after a 20 ms jitter
buffer. While you're quiet nothing is sent, the helper sleeps and the output is
silence.

With Use less CPU (voicefx.light()) the helper is started with ONIONBOARD_LESS_CPU=1:
an add-on that has the lighter model converts 40 ms a call instead of 20 (about a
third less CPU), and its "ready" says so (chunk_s): the jitter buffer and the
drop-ahead limits follow the chunk, so you're ~40 ms further behind. Switching it
takes effect the next time the AI voice starts; an older add-on ignores it.

If the helper falls behind, the last 5 ms fade out; if nothing comes back for
300 ms while you talk (it crashed or hung), the backup takes over with a 10 ms
crossfade: a built-in voice preset by default, so your real voice still isn't
heard. "mic" (your own voice) and "mute" are the other backups.

Speaking another language (`dub_on`): the helper gets the translated computer
voice's lines (`dub()`) instead of your mic, so the AI voice says them; your mic
only feeds the speech recognition (VoiceChain.tap) and is never heard.
"""
from __future__ import annotations

import logging
import math
from collections import deque
from collections.abc import Callable, Sequence

import numpy as np

from soundboard.sounds import library
from soundboard.online.network import net
from soundboard.addons.modules import ModuleInfo, runtime_step
from soundboard.speech.ai import resample
from soundboard.speech.realtime.service import ServiceHost

log = logging.getLogger(__name__)

MODULE_ID = "ai-voices"
VOICE_RATE = 24000          # what the helper sends back
CHUNK_S = 0.02              # what the helper converts at a time (its "ready" can say more)
JITTER_S = 0.02             # buffered before playing (one helper chunk)
MAX_BUFFER_S = 0.06         # more than this queued: drop the oldest down to TRIM_TO_S
TRIM_TO_S = 0.03            # (the pre-roll comes back in one go when you start talking:
                            # that's the quiet before your first word, and keeping it
                            # would leave you that much further behind for good)
STARVE_S = 0.3              # nothing back for this long while talking: use the backup
FADE_S = 0.005              # fade-out when the buffer runs dry
XFADE_S = 0.01              # crossfade to and from the backup
PREROLL_S = 0.2
HANG_S = 0.3
BACKUP_PRESET = "Masked caller"     # hides your voice if the AI voice stops
BACKUPS = ("voice", "mic", "mute")
LATENCY_S = 0.075           # typical: 20 ms chunks + ~32 ms model look-ahead + buffer


def buffer_limits(chunk_s: float) -> tuple[float, float, float]:
    """(jitter, max, trim to) in seconds for helper chunks of `chunk_s`: one chunk
    buffered before playing; more than two chunks and 20 ms queued is dropped down to a
    chunk and 10 ms (for 20 ms chunks: JITTER_S, MAX_BUFFER_S, TRIM_TO_S)."""
    return chunk_s, 2 * chunk_s + 0.02, chunk_s + 0.01


def latency_s(chunk_s: float) -> float:
    """About how far behind you the voice is with helper chunks of `chunk_s`: a longer
    chunk waits longer to fill and is buffered longer."""
    return LATENCY_S + 2 * (chunk_s - CHUNK_S)


TABS = ("onion", "trained", "clip", "computer")   # the AI voices card's tabs


def clean_settings(raw) -> dict:
    """Saved AI voice settings (the speech settings' "ai"), each field of the right
    type and range or its default, so the card always opens."""
    raw = raw if isinstance(raw, dict) else {}
    out = {"voice": "", "auto_pitch": True, "pitch": 0.0, "backup": "voice"}
    if isinstance(raw.get("voice"), str):
        out["voice"] = raw["voice"]
    if isinstance(raw.get("auto_pitch"), bool):
        out["auto_pitch"] = raw["auto_pitch"]
    p = raw.get("pitch")
    if isinstance(p, (int, float)) and not isinstance(p, bool) and math.isfinite(p):
        out["pitch"] = round(min(max(float(p), -12.0), 12.0) * 2) / 2
    if raw.get("backup") in BACKUPS:
        out["backup"] = raw["backup"]
    favs = raw.get("favorites")   # starred voices' ids, in the order starred
    if isinstance(favs, list):
        kept = list(dict.fromkeys(f for f in favs if isinstance(f, str) and f))
        if kept:
            out["favorites"] = kept[:100]
    if raw.get("tab") in TABS[1:]:   # the card's tab open last time (Onion voices: none)
        out["tab"] = raw["tab"]
    return out


class TalkGate:
    """Talking or not, from the block level against a slowly tracked noise floor
    (the live-voice helper's Segmenter idea, per block, cheap enough for the audio
    thread)."""

    def __init__(self, hang_s: float = HANG_S, min_level: float = 0.008):
        self.hang_s, self.min_level = hang_s, min_level
        self.floor = 0.0
        self.open = False
        self.quiet_s = 0.0

    def update(self, m: np.ndarray, rate: int) -> bool:
        rms = float(np.sqrt(np.mean(m * m))) if len(m) else 0.0
        th = max(self.min_level, self.floor * 3.0)
        if not self.open:
            a = 0.2 if rms < self.floor else 0.01     # falls fast, rises slowly
            self.floor += (rms - self.floor) * a
            if rms > th:
                self.open, self.quiet_s = True, 0.0
        elif rms > th * 0.7:
            self.quiet_s = 0.0
        else:
            self.quiet_s += len(m) / rate
            if self.quiet_s >= self.hang_s:
                self.open = False
        return self.open


class VoiceSource:
    """The converted voice, for `VoiceChain.source`. `feed` is where the mic goes
    (ServiceHost.feed); `send_quiet` tells the helper you stopped talking."""

    def __init__(self, feed: Callable[[np.ndarray, int], None],
                 send_quiet: Callable[[], None] | None = None, backup: str = "voice"):
        self.feed = feed
        self.send_quiet = send_quiet
        self.backup = backup if backup in BACKUPS else "voice"
        self.gate = TalkGate()
        self.chunk_s = CHUNK_S                # the helper's chunk (set from its "ready")
        self.rate = 0                         # the mic's, written by the audio thread
        self.ready = False                    # the helper said "ready"
        self.dead = False                     # the helper is gone: backup only
        self._pre: deque[np.ndarray] = deque()
        self._pre_s = 0.0
        self._ring: deque[np.ndarray] = deque()
        self._ring_n = 0                      # samples queued (approximate across threads)
        self._head = np.zeros(0, np.float32)  # the part of a block already started
        self._playing = False
        self._starved_s = 0.0
        self._last = 0.0                      # last sample played (for the fade-out)
        self._mix = 0.0                       # 0 = AI voice, 1 = backup (crossfade)
        self._rs = None
        self._rs_rate = 0
        self._backup_fx: list = []
        self._backup_rate = 0
        self._was_talking = False
        self.underruns = 0
        self.dropped = 0
        self.dub_on = False                   # lines from dub() stand in for the mic
        self._dub: deque[np.ndarray] = deque()   # at the mic's rate
        self._dub_head = np.zeros(0, np.float32)

    # ------------------------------------------------------------ reader thread
    def push(self, pcm: bytes):
        """Converted audio from the helper (int16, 24 kHz)."""
        rate = self.rate
        if not rate:
            return
        y = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768.0
        if rate != self._rs_rate:
            self._rs = resample.make(VOICE_RATE, rate)    # steady, not in soxr's lumps
            self._rs_rate = rate
        if rate != VOICE_RATE:
            assert self._rs is not None   # made for this rate above
            y = self._rs.resample_chunk(y)
        if len(y):
            self._ring.append(y)
            self._ring_n += len(y)

    # ------------------------------------------------------------ speaker thread
    def dub(self, mono: np.ndarray, rate: int):
        """A translated line to say in the AI voice (while `dub_on`). Queued at the
        mic's rate; the speaker waits the line's length before sending the next."""
        to = self.rate
        if not to or not len(mono):
            return
        y = np.asarray(mono, np.float32)
        if rate != to:
            rs = resample.make(rate, to)
            y = np.concatenate([rs.resample_chunk(y),
                                rs.resample_chunk(np.zeros(rate // 50, np.float32))])
        self._dub.append(y.astype(np.float32, copy=False))

    def clear_dub(self):
        self._dub.clear()
        self._dub_head = np.zeros(0, np.float32)   # (the audio thread may keep one block)

    def _take_dub(self, n: int) -> np.ndarray:
        out = np.zeros(n, np.float32)
        got = 0
        while got < n:
            if not len(self._dub_head):
                if not self._dub:
                    break
                self._dub_head = self._dub.popleft()
                continue
            k = min(n - got, len(self._dub_head))
            out[got:got + k] = self._dub_head[:k]
            self._dub_head = self._dub_head[k:]
            got += k
        return out

    # ------------------------------------------------------------ audio thread
    def process(self, m: np.ndarray, rate: int) -> np.ndarray:
        """Mono mic block -> mono voice block of the same length."""
        self.rate = rate
        n = len(m)
        if self.dub_on:                       # the translated lines, never your mic
            m = self._take_dub(n)
        dt = n / rate
        talking = self.gate.update(m, rate)
        if self.ready and not self.dead:
            self._send(m, rate, talking)
        if not self.ready or self.dead:
            return self._backup(m, rate)
        # keep the delay short: a burst that piled up is dropped, oldest first
        have = self._ring_n + len(self._head)
        jitter, most, trim = buffer_limits(self.chunk_s)
        if have > most * rate:
            self._drop(have - int(trim * rate))
        if not self._playing and self._ring_n + len(self._head) >= jitter * rate:
            self._playing = True
        y = self._take(n) if self._playing else None
        if y is not None:
            self._starved_s = 0.0
            out = y
        else:
            if self._playing:                 # ran dry: fade, then buffer again
                if talking:                   # (after you stop, that's just the end)
                    self.underruns += 1
                self._playing = False
            if talking:
                self._starved_s += dt
            else:
                self._starved_s = 0.0
            out = self._fade_tail(n, rate)
        # the backup takes over while the helper has been silent too long
        want = 1.0 if self._starved_s >= STARVE_S else 0.0
        if want or self._mix:
            out = self._crossfade(out, m, rate, want)
        if len(out):
            self._last = float(out[-1])
        return out

    def _send(self, m: np.ndarray, rate: int, talking: bool):
        if talking:
            if self._pre:                     # what came just before you started
                for b in self._pre:
                    self.feed(b, rate)
                self._pre.clear()
                self._pre_s = 0.0
            self.feed(m, rate)
            self._was_talking = True
            return
        if self._was_talking:
            self._was_talking = False
            if self.send_quiet is not None:
                self.send_quiet()
        self._pre.append(m.copy())
        self._pre_s += len(m) / rate
        while self._pre_s > PREROLL_S and len(self._pre) > 1:
            self._pre_s -= len(self._pre.popleft()) / rate

    def _drop(self, k: int):
        """Throw away the oldest `k` queued samples."""
        self.dropped += k
        h = min(k, len(self._head))
        self._head = self._head[h:]
        k -= h
        while k > 0 and self._ring:
            b = self._ring.popleft()
            self._ring_n -= len(b)
            if len(b) > k:
                self._head = b[k:]
                k = 0
            else:
                k -= len(b)

    def _take(self, n: int) -> np.ndarray | None:
        have = len(self._head) + self._ring_n
        if have < n:
            return None
        parts = [self._head]
        got = len(self._head)
        while got < n:
            b = self._ring.popleft()
            self._ring_n -= len(b)
            parts.append(b)
            got += len(b)
        buf = np.concatenate(parts)
        self._head = buf[n:]
        return buf[:n]

    def _fade_tail(self, n: int, rate: int) -> np.ndarray:
        out = np.zeros(n, np.float32)
        k = min(n, max(1, int(FADE_S * rate)))
        if self._last:
            out[:k] = self._last * np.linspace(1.0, 0.0, k, endpoint=False, dtype=np.float32)
            self._last = 0.0
        return out

    def _crossfade(self, out: np.ndarray, m: np.ndarray, rate: int, want: float) -> np.ndarray:
        b = self._backup(m, rate)
        step = len(m) / (XFADE_S * rate)
        m0 = self._mix
        m1 = min(want, m0 + step) if want > m0 else max(want, m0 - step)
        self._mix = m1
        g = np.linspace(m0, m1, len(m), dtype=np.float32)
        return out * (1.0 - g) + b * g

    def _backup(self, m: np.ndarray, rate: int) -> np.ndarray:
        if self.backup == "mic":
            return m
        if self.backup == "mute":
            return np.zeros_like(m)
        if rate != self._backup_rate:
            self._backup_fx = backup_effects(rate)
            self._backup_rate = rate
        y = m
        for e in self._backup_fx:
            try:
                z = e.run(y, rate)
                if z.shape == y.shape and np.all(np.isfinite(z)):
                    y = z.astype(np.float32, copy=False)
            except Exception:  # noqa: BLE001 - the backup must never stop the mic
                pass
        return y

    def latency(self) -> float:
        return latency_s(self.chunk_s)


def backup_effects(rate: int) -> list:
    """The built-in preset that stands in when the AI voice can't."""
    from engine.dsp import voicefx
    out = []
    for etype, cfg in voicefx.PRESETS.get(BACKUP_PRESET, {}).items():
        cls = voicefx.REGISTRY.get(etype)
        if cls is not None:
            try:
                out.append(cls(rate, {**voicefx.defaults(etype), **cfg}))
            except Exception:  # noqa: BLE001
                log.warning("backup voice effect %r couldn't start", etype, exc_info=True)
    return out


def helper_env(env: dict[str, str]) -> dict[str, str]:
    """The helper's environment: ONIONBOARD_LESS_CPU=1 with Use less CPU (the lighter
    model, when the add-on has it), ONIONBOARD_MY_AI_VOICES, your own voices' file
    (a copy shipped with the app doesn't have them in its voices.json), and where your
    imported voices are (aivoiceimport.helper_vars)."""
    from engine.dsp import voicefx
    from soundboard.speech.ai import aivoicelist
    from soundboard.speech.ai import aivoiceimport
    env = {**env, "ONIONBOARD_MY_AI_VOICES": str(aivoicelist.path()), **aivoiceimport.helper_vars()}
    return {**env, "ONIONBOARD_LESS_CPU": "1"} if voicefx.light() else env


class AiVoiceController:
    """Starts and stops the helper and plugs its voice into the chain. `on_event`
    gets the helper's events (from background threads) plus {"type": "stopped"}."""

    def __init__(self, chain, on_event: Callable[[dict], None]):
        self.chain = chain
        self.on_event = on_event
        self.host: ServiceHost | None = None
        self.source: VoiceSource | None = None
        self.backup = "voice"
        self.dub_on = False

    @property
    def running(self) -> bool:
        return self.host is not None

    @property
    def preparing(self) -> bool:
        """Its add-on is still being got ready: the helper hasn't been started yet."""
        return bool(getattr(self.host, "preparing", False))

    def start(self, module: ModuleInfo, voice: str, auto_pitch: bool = True,
              pitch: float = 0.0, args: Sequence[str] = ()):
        self.stop()
        argv = ["--voice", voice, "--pitch", f"{float(pitch):g}"]
        if not auto_pitch:
            argv.append("--no-auto-pitch")
        holder: list[ServiceHost] = []
        host = ServiceHost(module.command_line(argv + list(args)),
                           lambda ev: self._event(ev, holder[0] if holder else None),
                           cwd=module.path,
                           log_path=library.APP_DIR / f"module-{module.id}.log",
                           name=module.id, env=helper_env(net.child_env("voices")),
                           on_audio=lambda pcm: self._audio(pcm, holder[0] if holder else None),
                           make_resampler=resample.make,
                           prepare=runtime_step(module.path / ".venv"))
        holder.append(host)
        src = VoiceSource(host.feed, lambda: host.feed_json({"type": "quiet"}), self.backup)
        src.dub_on = self.dub_on
        self.host, self.source = host, src
        try:
            host.start()
        except RuntimeError:
            self.host = self.source = None
            raise
        # on straight away: until the voice is ready the backup covers your mic
        self.chain.source = src

    # queued in order with the mic audio: a direct send waited (up to 250 ms, on the
    # UI thread) for the sender to finish the audio it was writing. `early`: another voice
    # picked before the helper has called back is the one it goes on with
    def set_voice(self, voice: str, pitch: float = 0.0):
        if self.host is not None:
            self.host.feed_json({"type": "config", "voice": voice, "pitch": float(pitch)},
                                early=True)

    def set_auto_pitch(self, on: bool):
        if self.host is not None:
            self.host.feed_json({"type": "config", "auto_pitch": bool(on)}, early=True)

    def set_dub(self, on: bool):
        """Speaking another language: the AI voice says the translated lines (dub())
        instead of converting your mic."""
        self.dub_on = bool(on)
        src = self.source
        if src is not None:
            src.dub_on = self.dub_on
            if not on:
                src.clear_dub()

    def dub(self, mono: np.ndarray, rate: int) -> bool:
        """False when there's no AI voice running to say it."""
        src = self.source
        if src is None or not self.dub_on:
            return False
        src.dub(mono, rate)
        return True

    def clear_dub(self):
        src = self.source
        if src is not None:
            src.clear_dub()

    def set_backup(self, backup: str):
        self.backup = backup if backup in BACKUPS else "voice"
        if self.source is not None:
            self.source.backup = self.backup

    def give_up(self):
        """A helper that never got ready: it's stopped, and the backup keeps covering
        your mic until you press Stop (as when it dies)."""
        if self.source is not None:
            self.source.dead = True
        if self.host is not None:
            self.host.stop()

    def stop(self):
        h, self.host = self.host, None
        self.source = None
        self.chain.source = None
        if h is not None:
            h.stop()

    def _audio(self, pcm: bytes, host):
        src = self.source
        if host is self.host and src is not None:
            src.push(pcm)

    def _event(self, ev: dict, host):
        if host is None or host is not self.host:
            return              # one we already stopped, still saying goodbye
        t = ev.get("type")
        src = self.source
        if t == "ready" and src is not None:
            try:   # an older add-on doesn't say: 20 ms
                chunk = float(ev.get("chunk_s", CHUNK_S))
            except (TypeError, ValueError):
                chunk = CHUNK_S
            src.chunk_s = min(max(chunk, 0.01), 0.1) if math.isfinite(chunk) else CHUNK_S
            src.ready = True
        elif t == "stats" and src is not None:
            ev = {**ev, "latency_s": src.latency()}
        elif t in ("stopped", "error") and src is not None and (t == "stopped" or not src.ready):
            # it died or couldn't load: the backup voice keeps covering your mic until
            # you press Stop (falling back to your real voice would give it away)
            src.dead = True
            if t == "error":
                self.on_event(ev)
                host.stop()
                self.on_event({"type": "stopped", "text": str(ev.get("text", ""))})
                return
        self.on_event(ev)

    def shutdown(self):
        self.stop()
