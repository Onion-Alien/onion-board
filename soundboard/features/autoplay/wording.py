"""The words the Autoplay tab shows: its presets and choices, an autoplay's pace and what
it's doing now."""
from __future__ import annotations

from PySide6.QtCore import QLocale

from soundboard.features.autoplay import model
from soundboard.features.autoplay.model import fmt
from soundboard.i18n import _, current


def presets():
    return (
        ("silence", "ear", _("Break the silence"), _("Play a sound after a random pause.")),
        ("all", "shuffle", _("Shuffle everything"), _("Play your whole board without repeats.")),
        ("times", "clock", _("At set times"), _("Choose times and days of the week.")),
        ("event", "star", _("On an event"), _("React to a full-screen app, your mic or a sound.")),
    )


def schedules():
    return {"random": _("Random pause"), "same": _("Fixed pause"), "times": _("At set times"),
            "nonstop": _("Non-stop"), "event": _("On an event")}


def events():
    return {"game": _("A full-screen app opens"), "mic": _("I turn on my mic in Onion Board"),
            "talk": _("I stop talking"), "play": _("I play a sound")}


def orders():
    return {"shuffle": (_("Shuffle"), _("Play each sound once before repeating.")),
            "random": (_("Random"), _("Allow repeats.")),
            "order": (_("In order"), _("Follow board order."))}


def rules():
    return {"busy": _("If a sound is playing"), "count": _("Sound limit"),
            "time": _("Time limit"), "hours": _("Active hours"),
            "game": _("Only with a full-screen app"), "talking": _("Pause while I talk"),
            "ears": _("Headphones only"), "volume": _("Volume"),
            "quiet": _("Only after quiet for")}


def weekdays():
    locale = QLocale(current())
    return [locale.dayName(i, QLocale.FormatType.ShortFormat) for i in range(1, 8)]


def pace(a):
    if a.when == "random":
        return _("Every {lo}–{hi} min", lo=a.lo, hi=a.hi)
    if a.when == "same":
        return _("Every {n} min", n=a.gap)
    if a.when == "event":
        return events()[a.event]
    if a.when == "nonstop":
        return _("Non-stop")
    days = sorted(a.days)
    label = (_("Every day") if len(days) == 7 else _("Weekdays") if days == list(range(5))
             else _("Weekends") if days == [5, 6] else
             ", ".join(weekdays()[i] for i in days) or _("Pick a day."))
    return " · ".join([label, ", ".join(sorted(a.times)) or _("Add a time.")])


def state(a: model.Autoplay) -> str:
    """What a running autoplay is doing now."""
    if a.now:
        return _("Playing") if a.heard else _("Waiting")
    if a.held == "game":
        return _("Waiting for a full-screen app")
    if a.held == "quiet":
        return _("Waiting for quiet")
    if a.held == "hours" and "hours" in a.rules:
        return _("Waiting until {time}", time=a.rules["hours"][0])
    if a.held or a.when == "nonstop":
        return _("Waiting")
    return _("Listening") if a.when == "event" else _("Next in {time}", time=fmt(a.left))


def stop_message(text):
    # Split the runner's notification after the name, which can itself contain quotes.
    name, sep, reason = text.removeprefix("“").rpartition("” stopped: ")
    if not sep:
        return text
    if reason.startswith("there are no sounds"):
        return _("“{name}” stopped. No sounds available.", name=name)
    return _("“{name}” stopped. Check your audio device in Setup.", name=name)
