"""An autoplay is three blocks, When + What + Rules, and the clock
that runs it. A new way to start is one more WHEN, a new limit one more RULE."""
from __future__ import annotations

import copy
import itertools
import logging
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from PySide6.QtCore import QObject, QTimer, Signal

from soundboard.audio.shuffle import ShuffleBag
from soundboard.core import tips, usage
from soundboard.sounds.tags import split_tag, sub_tag
from soundboard.ui.sounds.linkbar import PLAY_ID as LINK_ID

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
GAME_AWAY_S = 60.0  # a game back in front sooner than this didn't start again

WHEN = (("random", "shuffle", "Random pause"), ("same", "repeat", "Same pause"),
        ("times", "clock", "At set times"), ("nonstop", "play", "Non-stop"),
        ("event", "star", "When something happens"))
EVENTS = {"game": ("A full-screen game opens", "when a full-screen game opens"),
          "mic": ("I turn my mic on here", "when I turn my mic on"),
          "talk": ("I stop talking", "when I stop talking"),
          "play": ("After I play a sound myself", "after I play a sound myself")}
BUSY = {"wait": "wait for it", "skip": "skip this one", "over": "play over it"}
ORDER = (("shuffle", "Shuffle", "Every sound once before any comes back"),
         ("random", "Fully random", "Any sound, any time, even twice in a row"),
         ("order", "In order", "Top to bottom, as on your board"))
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# key -> (icon, words, what it starts with)
RULES = {
    "busy": ("layers", "If a sound is already playing", "wait"),
    "count": ("stop", "Stop after", 20),
    "time": ("clock", "Stop after", 60),
    "hours": ("history", "Only between", ("18:00", "23:00")),
    "game": ("gamepad", "Only while a game is full screen", True),
    "talking": ("mic", "Not while I'm talking", True),
    "ears": ("headphones", "Only in my headphones", True),
    "volume": ("volume", "Volume", 80),
}
RULE_MENU = {"count": "Stop after a number of sounds", "time": "Stop after a while",
             "hours": "Only between two times", "volume": "Its own volume"}
ICONS = ("shuffle", "ear", "clock", "star", "autoplay")
RUNNING = ("running", "left", "total", "at", "due", "now", "heard", "until", "held", "played",
           "failed", "ran", "id")
_ids = itertools.count(1)


def clean_pic(raw) -> str:
    """A picture's id as saved, or "" (anything else could name a file elsewhere)."""
    return raw if isinstance(raw, str) and re.fullmatch(r"[0-9a-f]{12}", raw) else ""


def clock(t) -> tuple[int, int] | None:
    """ "18:05" as (18, 5); None when it isn't a time."""
    try:
        h, m = map(int, t.split(":"))
    except (AttributeError, ValueError):
        return None
    return (h, m) if 0 <= h < 24 and 0 <= m < 60 else None


@dataclass
class Autoplay:
    name: str
    icon: str = "shuffle"
    when: str = "random"
    lo: int = 5
    hi: int = 20
    gap: int = 10
    times: list = field(default_factory=lambda: ["18:00"])
    days: list = field(default_factory=lambda: [0, 1, 2, 3, 4])
    event: str = "game"
    everything: bool = False
    picks: list = field(default_factory=list)   # "Memes" or "Memes / Loud"
    ids: list = field(default_factory=list)     # sounds picked one by one (with the picks)
    order: str = "shuffle"
    rules: dict = field(default_factory=lambda: {"busy": "wait"})
    simple: bool = False   # only the few settings its preset needs; More options shows all
    pic: str = ""        # the id of its own picture, shown instead (picture.py)
    id: int = field(default_factory=lambda: next(_ids))
    # as it runs (RUNNING: not saved)
    running: bool = False
    left: float = 0.0
    total: float = 1.0
    at: datetime | None = None   # its next set time
    due: bool = False   # its moment came: it plays as soon as its rules let it
    now: str = ""       # the sound it's playing
    heard: bool | None = False   # ...and it has started (None: it's being made first)
    until: float = 0.0  # ...or is given up on (monotonic), still being read in
    held: str = ""      # what it waits for: "sound" or a rule
    played: int = 0
    failed: int = 0     # sounds in a row that couldn't play
    ran: float = 0.0

    def to_raw(self) -> dict:
        return {k: copy.deepcopy(v) for k, v in self.__dict__.items() if k not in RUNNING}

    @classmethod
    def from_raw(cls, raw) -> Autoplay | None:
        """One out of the settings file; a setting that makes no sense gets its default."""
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
            return None
        a = cls(raw["name"][:40] or "Autoplay")
        for k in ("lo", "hi", "gap"):
            if type(raw.get(k)) is int:
                setattr(a, k, min(600, max(1, raw[k])))
        a.hi = max(a.lo, a.hi)
        for k, known in (("when", [w[0] for w in WHEN]), ("event", EVENTS),
                         ("order", [o[0] for o in ORDER]), ("icon", ICONS)):
            if raw.get(k) in list(known):
                setattr(a, k, raw[k])
        a.pic = clean_pic(raw.get("pic"))
        for k in ("everything", "simple"):
            setattr(a, k, raw.get(k) is True)
        if isinstance(raw.get("times"), list):
            a.times = [t for t in raw["times"] if clock(t) is not None]
        if isinstance(raw.get("days"), list):
            a.days = [d for d in range(7) if d in raw["days"]]
        if isinstance(raw.get("picks"), list):
            a.picks = [p for p in raw["picks"] if isinstance(p, str)]
        if isinstance(raw.get("ids"), list):
            a.ids = [s for s in raw["ids"] if isinstance(s, str)]
        rules = raw.get("rules")
        for k, v in (rules.items() if isinstance(rules, dict) else ()):
            if k == "busy":
                ok = v in list(BUSY)
            elif k == "hours":
                ok = isinstance(v, (list, tuple)) and len(v) == 2 and None not in map(clock, v)
            elif k in ("count", "time", "volume"):
                ok = type(v) is int and 1 <= v <= (200 if k == "volume" else 999)
            else:
                ok = k in RULES and v is True
            if ok:
                a.rules[k] = v
        return a

    def wrong(self, sounds) -> str:
        """Why it can't start yet; "" when it can."""
        if not self.everything and not self.picks and not self.ids:
            return "Pick at least one category or sound first."
        if not self.pool(sounds):
            return "There are no sounds in what you picked."
        if self.when == "times" and not self.times:
            return "Add at least one time first."
        if self.when == "times" and not self.days:
            return "Pick at least one day first."
        return ""

    def next_time(self, now: datetime) -> datetime:
        """The first of its set times after `now`."""
        for d in range(8):
            day = now + timedelta(days=d)
            if day.weekday() in self.days:
                for h, m in sorted(t for t in map(clock, self.times) if t is not None):
                    at = day.replace(hour=h, minute=m, second=0, microsecond=0)
                    if at > now:
                        return at
        return now + timedelta(days=7)

    def in_hours(self, now: datetime) -> bool:
        lo, hi = (clock(t) or (0, 0) for t in self.rules["hours"])
        t = (now.hour, now.minute)
        return lo <= t < hi if lo < hi else t >= lo or t < hi   # (or over midnight)

    def what(self, sounds=()) -> str:
        if self.everything:
            return "All sounds"
        names = [split_tag(p)[1] or p for p in self.picks] + [m.name for m in self.single(sounds)]
        if not names:
            return "Nothing picked yet"
        return ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")

    def pace(self) -> str:
        if self.when == "random":
            return f"every {self.lo} to {self.hi} min"
        if self.when == "same":
            return f"every {self.gap} min"
        if self.when == "nonstop":
            return "non-stop"
        if self.when == "event":
            return EVENTS[self.event][1]
        d = sorted(self.days)
        days = ("every day" if len(d) == 7 else "on weekdays" if d == [0, 1, 2, 3, 4]
                else "on weekends" if d == [5, 6]
                else ", ".join(DAYS[i] for i in d) or "no days")
        return f"{', '.join(sorted(self.times)) or 'no times'} {days}"

    def sentence(self) -> str:
        order = {"shuffle": "shuffled", "random": "fully random", "order": "in order"}[self.order]
        return " · ".join((self.what(), self.pace(), order))

    def pool(self, sounds) -> list[str]:
        if self.everything:
            return [m.id for m in sounds]
        ids = set(self.ids)
        return [m.id for m in sounds if m.id in ids or any(p in m.tags for p in self.picks)]

    def single(self, sounds) -> list:
        """The sounds picked one by one that are on the board (a deleted one can come back)."""
        ids = set(self.ids)
        return [m for m in sounds if m.id in ids]


PRESETS = (
    ("silence", "ear", "Break the silence",
     "A random sound after a random quiet break."),
    ("all", "shuffle", "Shuffle everything", "Your whole board, one sound after another."),
    ("times", "clock", "At set times", "The same time every day, like a stream intro."),
    ("event", "star", "When something happens", "A game opens, or you stop talking."),
)


def preset(key: str) -> Autoplay:
    if key == "silence":
        return Autoplay("Break the silence", "ear", simple=True)
    if key == "all":
        return Autoplay("Shuffle everything", "shuffle", "nonstop", everything=True)
    if key == "times":
        return Autoplay("At set times", "clock", "times")
    if key == "event":
        return Autoplay("When a game opens", "star", "event")
    return Autoplay("My autoplay", "autoplay")


def fmt(s: float) -> str:
    s = max(0, int(s + 0.999))
    h, m = divmod(s, 3600)
    return f"{h}:{m // 60:02d}:{m % 60:02d}" if h else f"{m // 60}:{m % 60:02d}"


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
        a.now = a.held = ""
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

    def _fire(self, a: Autoplay):
        pool = self._playable(a)
        if not pool:
            self.stop(a)
            usage.used("autoplay-stopped-error")
            self.note.emit(f"“{a.name}” stopped: there are no sounds it can play.")
            return
        if a.order == "shuffle":
            a.now = self.bag.next(str(a.id), pool) or pool[0]
        elif a.order == "random":
            a.now = self.rng.choice(pool)
        else:
            a.now = pool[a.played % len(pool)]
        a.played += 1
        a.due, a.held, a.heard = False, "", False
        a.until = time.monotonic() + LOAD_S
        self._play(a)

    def _play(self, a: Autoplay):
        """Plays a.now, or keeps it for the next tick while it's being read in."""
        got = self.mw.playctl.play_auto(a.now, ears="ears" in a.rules,
                                        volume=a.rules.get("volume", 100) / 100)
        if got == "playing":
            a.heard, a.failed = True, 0
            usage.used("autoplay-played")
        elif got == "making":
            a.until = time.monotonic() + MAKE_S
            a.heard = None
        elif got == "no":
            a.until, a.failed = 0.0, a.failed + 1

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
        return ""

    def tick(self):
        if self.mw._shut_down:
            return
        now = time.monotonic()
        dt = min(2.0, now - self._last) * self.speed   # (a sleeping PC isn't a pause)
        self._last = now
        self._event(self._look(now))
        playing, moved = self.mw.engine.playing(), False
        for a in self.running():
            a.ran += dt
            if a.now:
                if not self._ended(a, playing):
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

    def copy(self, a: Autoplay) -> Autoplay:
        b = copy.deepcopy(a)
        b.id, b.running, b.now, b.held, b.due = next(_ids), False, "", "", False
        b.name = a.name[:38] + " 2"
        return b

    def counts(self) -> list[tuple[str, int, list[tuple[str, int]]]]:
        """Each category, how many sounds it has, and its subcategories with theirs."""
        cfg = self.mw.cfg

        def n(tag):
            return sum(tag in m.tags for m in cfg.sounds)
        return [(c, n(c), [(s, n(sub_tag(c, s))) for s in cfg.subcategories.get(c, [])])
                for c in cfg.categories]
