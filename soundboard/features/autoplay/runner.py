"""Coordinate Autoplay timers, playback and events on the Qt thread."""
from __future__ import annotations

import logging
import random
import time
from datetime import datetime

from PySide6.QtCore import QObject, QTimer, Signal

from engine.playback.engine import JOIN_AHEAD_S
from engine.playback.shuffle import ShuffleBag
from soundboard.core import tips
from soundboard.core.community import achievements
from soundboard.core.reports import usage
from soundboard.features.autoplay.model import Autoplay
from soundboard.sounds.linkids import PLAY_ID as LINK_ID
from soundboard.sounds.boards.tags import sub_tag

log = logging.getLogger(__name__)
TICK_MS = 250
NONSTOP_S = 0.5     # non-stop: this much between two sounds
LOAD_S = 30.0       # a sound that's still being read in after this is passed over
MAKE_S = 60.0       # ...and one being made in the AI voice
FAILS = 3           # this many sounds in a row that can't play: it stops and says so
LATE_S = 120.0      # a set time missed by more (the PC slept) is skipped
TALK_LEVEL = 0.03   # the mic's peak (0..1) that counts as talking
TALKED_S = 0.5      # talking for this long, then quiet for QUIET_S, is "stopped talking"
QUIET_S = 1.5
OWN_S = 0.5         # on speakers the mic hears its sounds, and this much after them
COMING = 8          # this many sounds are picked ahead, for its Up next list
GAME_AWAY_S = 60.0  # a game back in front sooner than this didn't start again


class Runner(QObject):
    """Every running autoplay. The pause starts once the last sound ended; when its
    moment comes it plays as soon as its rules let it. Nothing runs by itself after a
    restart."""
    ticked = Signal()
    changed = Signal()   # one started, stopped, or moved on to a sound / a pause
    note = Signal(str)   # one stopped by itself: why

    def __init__(self, mw):
        super().__init__(mw)
        self.mw = mw
        self.items = [a for a in map(Autoplay.from_raw, mw.cfg.autoplays) if a is not None]
        self.speed = 1.0   # (the tests' clock can run faster; set times can't)
        self.rng, self.bag = random.Random(), ShuffleBag()
        self._last = self._game_look = 0.0
        self._game, self._game_gone = False, -GAME_AWAY_S
        self._mic_on = False
        self._talk_from = self._talk_to = self._voice_from = 0.0
        self._own_to = -OWN_S
        self._pressed = -10.0 ** 9   # the last sound played by hand (monotonic)
        self.timer = QTimer(self)
        self.timer.setInterval(TICK_MS)
        self.timer.timeout.connect(self.tick)

    def save(self):
        """Into the settings, when something about them changed."""
        raw = [a.to_raw() for a in self.items]
        if raw != self.mw.cfg.autoplays:
            self.mw.set_option("autoplays", raw)

    def retag(self, change):
        """A category or subcategory has a new name: change(tag) gives each pick's."""
        for a in self.items:
            a.picks = [change(p) for p in a.picks]
        self.changed.emit()

    def running(self) -> list[Autoplay]:
        return [a for a in self.items if a.running]

    # ---- start and stop
    def start(self, a: Autoplay):
        if not self.running():   # nothing was looked at while none ran
            self._game, self._mic_on = tips.fullscreen_in_front(), self._mic()
            self._talk_from = self._talk_to = self._voice_from = 0.0
            self._own_to = -OWN_S
            self._last = time.monotonic()
        a.running, a.played, a.failed, a.ran = True, 0, 0, 0.0
        a.loud = self._pressed
        a.now = a.held = ""
        if a.order != "shuffle":   # (a shuffle goes on where it was: no repeats)
            a.coming = []
        self._pause(a)
        self.timer.start()
        log.info("autoplay started (%s)", a.when)
        usage.used("autoplay-started")
        if a.when in usage.AUTOPLAY_WHEN:
            usage.used(f"autoplay-when-{a.when}")
        if a.when == "event" and a.event in usage.AUTOPLAY_EVENTS:
            usage.used(f"autoplay-event-{a.event}")
        self.changed.emit()

    def stop(self, a: Autoplay):
        if not a.running:
            return
        a.running = a.due = False
        self._hush(a)
        a.held = ""
        if not self.running():
            self.timer.stop()
        self.changed.emit()

    def stop_all(self):
        for a in self.running():
            self.stop(a)

    def _hush(self, a: Autoplay):
        if a.now and a.heard:
            self.mw.playctl.drop_auto(a.now)
        a.now = ""

    def _pause(self, a: Autoplay):
        """Its next wait: until a moment comes."""
        a.due, a.held = False, ""
        if a.when == "times":
            now = datetime.now()
            a.at = a.next_time(now)
            a.total = max(1.0, (a.at - now).total_seconds())
        else:
            a.total = {"random": self.rng.uniform(a.lo, a.hi) * 60, "same": a.gap * 60.0,
                       "nonstop": NONSTOP_S}.get(a.when, 1.0)
        a.left = a.total

    def rewait(self, a: Autoplay):
        """Its When changed as it ran: a new wait starts."""
        if a.running and not a.now:
            self._pause(a)

    def next_now(self, a: Autoplay):
        usage.used("autoplay-next")
        self._hush(a)
        self._fire(a)
        self.changed.emit()

    # ---- a sound
    def _playable(self, a: Autoplay) -> list[str]:
        bad = {sid for sid, p in self.mw.pads.items() if p.state == "error"}
        return [s for s in a.pool(self.mw.cfg.sounds) if s not in bad]

    def _fill(self, a: Autoplay, pool: list[str], n: int = 1):
        """Picks ahead until `n` sounds wait in a.coming, all of them out of `pool`."""
        order, was = a.drawn or ("", frozenset())
        live = frozenset(pool)
        if order != a.order:
            a.coming = []
            self.bag.forget(str(a.id))
        elif a.order != "shuffle" and live - was:   # new sounds: they get their turn too
            a.coming = []
        a.drawn = (a.order, live)
        a.coming = [s for s in a.coming if s in live]
        while len(a.coming) < n:
            if a.order == "shuffle":
                sid = self.bag.next(str(a.id), pool) or pool[0]
            elif a.order == "random":
                sid = self.rng.choice(pool)
            else:
                last = a.coming[-1] if a.coming else a.now
                sid = pool[(pool.index(last) + 1) % len(pool) if last in live
                           else a.played % len(pool)]
            a.coming.append(sid)

    def _to_come(self, a: Autoplay) -> int:
        """How many of its next sounds are known: none once its sound limit is reached."""
        return max(0, min(COMING, a.rules.get("count", COMING + a.played) - a.played)
                   if a.running else 0)

    def up_next(self) -> list[tuple[Autoplay, tuple[str, ...], bool]]:
        """Each running autoplay, the sounds it plays next as picked by coming(), and
        whether they're its last ones (its sound limit): cheap enough for every tick.
        Several take turns, so there it's the next one of each, the soonest first."""
        live = sorted(self.running(),
                      key=lambda a: (bool(a.now), a.when == "event", a.left))
        out = []
        for a in live:
            n = self._to_come(a)
            ids = tuple(s for s in a.coming[:n if len(live) == 1 else min(n, 1)]
                        if self.mw.meta(s) is not None)
            if ids:
                out.append((a, ids, len(live) == 1 and len(ids) == n < COMING))
        return out

    def coming(self, a: Autoplay) -> list[str]:
        """The sounds it plays next, the first one first ([] when nothing follows)."""
        pool = self._playable(a)
        n = self._to_come(a)
        if not pool or not n:
            return []
        self._fill(a, pool, n)
        return a.coming[:n]

    def _is_shown(self, a: Autoplay, shown: tuple[str, ...], *at: int) -> bool:
        """The list the click came from is still how it is (a double click hits a row
        that has moved)."""
        return (a.running and tuple(a.coming[:len(shown)]) == shown
                and all(0 <= i < len(shown) for i in at))

    def play_coming(self, a: Autoplay, i: int, shown: tuple[str, ...]):
        """One of its next sounds, now; the others stay in their order."""
        if self._is_shown(a, shown, i):
            usage.used("autoplay-upnext-play-now")
            a.coming.insert(0, a.coming.pop(i))
            self.next_now(a)

    def drop_coming(self, a: Autoplay, i: int, shown: tuple[str, ...]):
        """Not this one, this time."""
        if self._is_shown(a, shown, i):
            usage.used("autoplay-upnext-removed")
            a.coming.pop(i)
            self.coming(a)
            self.changed.emit()

    def move_coming(self, a: Autoplay, i: int, to: int, shown: tuple[str, ...]) -> bool:
        if not self._is_shown(a, shown, i, to):
            return False
        usage.used("autoplay-upnext-reordered")
        a.coming.insert(to, a.coming.pop(i))
        self.changed.emit()
        return True

    def _fire(self, a: Autoplay):
        pool = self._playable(a)
        if not pool:
            self.stop(a)
            usage.used("autoplay-stopped-error")
            self.note.emit(f"“{a.name}” stopped: there are no sounds it can play.")
            return
        self._fill(a, pool)
        a.now = a.coming.pop(0)
        a.played += 1
        a.due, a.held, a.heard, a.no_fade = False, "", False, ""
        a.until = time.monotonic() + LOAD_S
        self._play(a)

    def _count_silent(self, a: Autoplay):
        """Silent Treatment: it played with its volume at 0. Never stops a play."""
        meta = getattr(self.mw, "meta", None)
        m = meta(a.now) if meta else None
        if m is None:
            return
        if (getattr(m, "volume", 1) * a.rules.get("volume", 100) == 0
                or getattr(self.mw.cfg, "sound_vol", 1) == 0):
            achievements.at_least("autoplay_silent", 1)

    def _play(self, a: Autoplay):
        """Plays a.now, or keeps it for the next tick while it's being read in."""
        got = self.mw.playctl.play_auto(a.now, ears="ears" in a.rules,
                                        volume=a.rules.get("volume", 100) / 100)
        if got == "playing":
            self._started(a)
        elif got == "making":
            a.until = time.monotonic() + MAKE_S
            a.heard = None
        elif got == "no":
            a.until, a.failed = 0.0, a.failed + 1

    def _started(self, a: Autoplay):
        a.heard, a.failed = True, 0
        usage.used("autoplay-played")
        if a.when == "event":   # a rule that reacts played (Reflexes)
            achievements.bump("autoplay_reacted")
        self._count_silent(a)

    def _fade_next(self, a: Autoplay, playing) -> bool:
        """Non-stop, with Settings' fade between songs on: a.now is nearly over, so the
        next one starts now, faded in. Any other When has a real pause between sounds."""
        cfg = self.mw.cfg
        if (cfg.song_fade <= 0 or a.when != "nonstop" or not a.heard or a.now not in playing
                or a.no_fade == a.now or a.ran >= a.rules.get("time", 10 ** 9) * 60):
            return False
        left = self.mw.engine.time_left(a.now)
        if left is None or left > cfg.song_fade + JOIN_AHEAD_S:
            return False
        nxt = next(iter(self.coming(a)), None)   # (none: its sound limit is reached)
        if nxt is None:
            return False
        secs = self.mw.playctl.fade_time(a.now, nxt)
        if not secs or self._blocked(a, [s for s in playing if s != a.now]):
            return False
        got = self.mw.playctl.play_auto(nxt, ears="ears" in a.rules,
                                        volume=a.rules.get("volume", 100) / 100,
                                        after=(a.now, secs))
        if got != "playing":   # it gets its turn as ever, once this one is over
            a.no_fade = a.now
            return False
        a.coming.pop(0)
        a.now, a.no_fade = nxt, ""
        a.played += 1
        self._started(a)
        return True

    def _ended(self, a: Autoplay, playing) -> bool:
        """Is a.now over (or never going to play)?"""
        if a.heard is None:
            status = self.mw.livesetups.auto_status(a.now)
            if status == "cancelled" or time.monotonic() > a.until:
                a.failed += 1
                return True
            if status == "ready":
                a.heard = False
                self._play(a)
            return False
        if a.now in playing:
            a.heard = True
            return False
        if a.heard:
            return True
        if time.monotonic() > a.until:
            return True
        if a.heard is False:
            self._play(a)
        return False

    # ---- what its rules and events look at
    def _mic(self) -> bool:
        e = self.mw.engine
        return bool(e.mic_enabled and not e.mic_muted)

    def _look(self, now: float) -> set[str]:
        """The events since the last tick."""
        out = set()
        if now - self._game_look >= 1.0:
            self._game_look = now
            game = tips.fullscreen_in_front()
            if game and not self._game and now - self._game_gone > GAME_AWAY_S:
                out.add("game")
            if self._game and not game:
                self._game_gone = now
            self._game = game
        mic = self._mic()
        if mic and not self._mic_on:
            out.add("mic")
        self._mic_on = mic
        e = self.mw.engine
        if any(a.now and a.when == "event" and a.event == "talk" for a in self.running()):
            self._own_to = now
        if e.mic_stream is not None and e.level_mic > TALK_LEVEL:
            if not self._talk_from:
                self._talk_from = now
            if now - self._own_to <= OWN_S:   # its own sound: or it would set itself off
                self._voice_from = 0.0
            elif not self._voice_from:
                self._voice_from = now
            self._talk_to = now
        elif self._talk_from and now - self._talk_to > QUIET_S:
            if self._voice_from and self._talk_to - self._voice_from >= TALKED_S:
                out.add("talk")
            self._talk_from = self._voice_from = 0.0
        return out

    def pressed(self, sid: str):
        """A sound was played by hand (not an autoplay's own, made ready late)."""
        if all(a.now != sid for a in self.running()):
            self._pressed = time.monotonic()
            self._event({"play"})

    def _event(self, events: set[str]):
        for a in self.running():
            if a.when == "event" and a.event in events and not a.now:
                a.due = True

    def _blocked(self, a: Autoplay, playing) -> str:
        """The rule that keeps it from playing now ("" = none)."""
        if "hours" in a.rules and not a.in_hours(datetime.now()):
            return "hours"
        if "game" in a.rules and not self._game:
            return "game"
        if "talking" in a.rules and self._talk_from:
            return "talking"
        if a.rules["busy"] != "over" and (
                self.mw.playctl.starting()   # (a sound still being read in counts)
                or any(b.now for b in self.running() if b is not a)
                or any(s == LINK_ID or s in self.mw._meta for s in playing)):
            return "sound"
        if "quiet" in a.rules and self._noise(a):
            return "quiet"
        return ""

    def _noise(self, a: Autoplay) -> bool:
        """Its quiet rule: has another sound played in the last few minutes?"""
        since = time.monotonic() - max(a.loud, self._pressed)
        return since * self.speed < a.rules["quiet"] * 60

    def _listen(self, now: float, playing):
        """Each one with the quiet rule notes when another sound last played (or was
        being read in)."""
        loading = self.mw.playctl.starting()
        for a in self.running():
            if "quiet" in a.rules and (any(s != a.now for s in playing)
                                       or loading and not (a.now and not a.heard)):
                a.loud = now

    def tick(self):
        if self.mw._shut_down:
            return
        now = time.monotonic()
        dt = min(2.0, now - self._last) * self.speed   # (a sleeping PC isn't a pause)
        self._last = now
        self._event(self._look(now))
        playing, moved = self.mw.engine.playing(), False
        self._listen(now, playing)
        for a in self.running():
            a.ran += dt
            if a.now:
                if not self._ended(a, playing):
                    if self._fade_next(a, playing):
                        playing = self.mw.engine.playing()
                        moved = True
                    continue
                a.now = ""
                moved = True
                if a.failed >= FAILS:
                    self.stop(a)
                    usage.used("autoplay-stopped-error")
                    self.note.emit(f"“{a.name}” stopped: its sounds can't play. Is a sound "
                                   "device picked in Setup?")
                    continue
                if a.played >= a.rules.get("count", 10 ** 9):
                    self.stop(a)
                    continue
                self._pause(a)
            if a.ran >= a.rules.get("time", 10 ** 9) * 60:
                self.stop(a)
                continue
            if a.due:
                pass
            elif a.when == "times" and a.at is not None:
                a.left = (a.at - datetime.now()).total_seconds()
                if a.left < -LATE_S:
                    self._pause(a)
                a.due = a.left <= 0
            elif a.when != "event":
                a.left = max(0.0, a.left - dt)
                a.due = a.left <= 0
            if not a.due:
                continue
            why = self._blocked(a, playing)
            moment = a.when in ("times", "event")   # one that's over doesn't come later
            if not why:
                self._fire(a)
                playing = self.mw.engine.playing()   # (the next one sees it)
                moved = True
            elif (why == "sound" and a.rules["busy"] == "skip"
                  and not (a.when == "event" and a.event == "play")   # (yours is playing)
                  or why in ("hours", "game") and moment):
                self._pause(a)
            else:
                moved |= a.held != why
                a.held = why
        self.ticked.emit()
        if moved:
            self.changed.emit()

    def counts(self) -> list[tuple[str, int, list[tuple[str, int]]]]:
        """Each category, how many sounds it has, and its subcategories with theirs."""
        cfg = self.mw.cfg

        def n(tag):
            return sum(tag in m.tags for m in cfg.sounds)
        return [(c, n(c), [(s, n(sub_tag(c, s))) for s in cfg.subcategories.get(c, [])])
                for c in cfg.categories]
