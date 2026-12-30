"""Tab labels, descriptions and rail order shared by the shell, settings and setup."""

from soundboard.i18n import _

# Saved tab numbers refer to insertion order. Append new tabs to keep old settings valid.
_TABS = {
    "sounds": (_("Sounds"), _("Your sound buttons: click one to play it")),
    "radio": (_("Radio"), _("Internet radio stations from around the world")),
    "apps": (_("Apps"), _("Send another program's sound (music player, game…)")),
    "triggers": (
        _("Triggers"),
        _("Play a sound when something shows up on your screen (“YOU DIED”…)"),
    ),
    "voice": (_("Voice"), _("Change your voice, speak another language, or use text-to-speech")),
    "setup": (_("Setup"), _("Pick where your sounds go (Discord, games, OBS…), test it")),
    "store": (
        _("Community"),
        _(
            "Sounds and voices players share, voted on by everyone: add "
            "them to your board or share your own"
        ),
    ),
    "pocket": (_("Pocket"), _("Play your pads from your phone (Onion Pocket)")),
    "autoplay": (_("Autoplay"), _("Play sounds on a schedule or after an event.")),
    "upnext": (_("Up next"), _("See what's playing and what plays next, in order.")),
}
TAB_KEYS = tuple(_TABS)
TABS = tuple(_TABS.values())
OPTIONAL_KEYS = tuple(key for key in TAB_KEYS if key not in ("sounds", "setup"))
TAB_INDEX = {key: i for i, key in enumerate(TAB_KEYS)}
BEFORE_SETUP = ("store", "pocket")  # on the rail before Setup


def rail_order(saved: list[str]) -> list[str]:
    """The tabs' keys in the rail's order: as dragged (Config.sidebar_order), any tab
    that order doesn't have in its usual place. Store and Pocket sit before Setup
    on the rail while keeping their original tab numbers. A key
    no tab has any more (the old "chat") is left out."""
    keys = [k for k in dict.fromkeys(saved) if k in TAB_INDEX]
    for k in TAB_KEYS:
        if k in keys:
            continue
        if k in BEFORE_SETUP and "setup" in keys:
            keys.insert(keys.index("setup"), k)
        elif k == "autoplay" and "triggers" in keys:  # (with what plays by itself)
            keys.insert(keys.index("triggers"), k)
        elif k == "upnext" and "sounds" in keys:   # (what the board plays: right under it)
            keys.insert(keys.index("sounds") + 1, k)
        else:
            keys.append(k)
    return keys


# what each tab is good for, said to sell it (the tab's own tooltip is the plain one)
PITCH = {
    "upnext": _("See what's playing and what plays next, in order."),
    "autoplay": _("Play sounds on a schedule or after an event."),
    "radio": _(
        "Thousands of live stations from all over the world. Listen yourself, or "
        "send one into the call for everyone."
    ),
    "apps": _(
        "Share Spotify, a video or a game's sound with your friends, kept apart from your own."
    ),
    "triggers": _(
        "Plays a sound by itself when something shows up in your game: a YOU "
        "DIED, a kill, a queue popping."
    ),
    "voice": _(
        "Change your voice live: robots, monsters, other languages, or let it speak what you type."
    ),
    "store": _(
        "Free sounds and voices other players shared and voted on. Add one in a "
        "click, or share your own."
    ),
    "pocket": _(
        "Your pads on your phone: scan a code and tap a pad on the phone to play "
        "it here. Nothing to install on the phone."
    ),
}
