"""Autoplay presets, settings and rules."""
from __future__ import annotations

import copy
import itertools
import re
from dataclasses import dataclass, field
from datetime import datetime

from soundboard.features.autoplay import schedule
from soundboard.sounds.boards.tags import split_tag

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
    "quiet": ("volume_off", "Only after this long without a sound", 5),
    "ears": ("headphones", "Only in my headphones", True),
    "volume": ("volume", "Volume", 80),
}
RULE_MENU = {"count": "Stop after a number of sounds", "time": "Stop after a while",
             "hours": "Only between two times", "volume": "Its own volume"}
ICONS = ("shuffle", "ear", "clock", "star", "autoplay")
RUNNING = ("running", "left", "total", "at", "due", "now", "heard", "until", "held", "played",
           "failed", "ran", "loud", "id", "coming", "drawn", "no_fade")
_ids = itertools.count(1)


def clean_pic(raw) -> str:
    """A picture's id as saved, or "" (anything else could name a file elsewhere)."""
    return raw if isinstance(raw, str) and re.fullmatch(r"[0-9a-f]{12}", raw) else ""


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
    loud: float = 0.0   # the last time another sound played (monotonic)
    coming: list = field(default_factory=list)   # the next sounds, picked ahead (runner.coming)
    no_fade: str = ""   # the sound its next one couldn't be faded in from
    drawn: tuple = ()   # the order and sounds they were picked from

    def duplicate(self) -> Autoplay:
        b = copy.deepcopy(self)
        b.id, b.running, b.now, b.held, b.due = next(_ids), False, "", "", False
        b.coming, b.drawn = [], ()
        b.name = self.name[:38] + " 2"
        return b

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
            a.times = [t for t in raw["times"] if schedule.clock(t) is not None]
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
                ok = (isinstance(v, (list, tuple)) and len(v) == 2
                      and None not in map(schedule.clock, v))
            elif k in ("count", "time", "volume", "quiet"):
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
        return schedule.next_time(now, self.days, self.times)

    def in_hours(self, now: datetime) -> bool:
        return schedule.in_hours(now, self.rules["hours"])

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
