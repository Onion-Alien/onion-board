"""The AI voices to pick from: the built-in ones and the ones you make yourself.

A voice is a blend of speakers from the add-on's voice model plus a formant and a
pitch (see addons/ai-voices/voices.json). The model holds a fixed set of speakers,
so new blends of them need no new download: the app carries the built-in list
(BUILT_IN, the same as the add-on's voices.json) and writes it, with your own voices,
into the installed add-on's voices.json (sync), which its helper reads. An add-on
downloaded before a voice was added gets that voice too.

Your own voices live in %APPDATA%\\OnionBoard\\ai-voices.json, not in config.json
(an older version rewrites the AI voice settings without fields it doesn't know) and
not only in the add-on's folder (updating or removing the add-on replaces that):

    {"version": 1, "voices": [voice, ...], "deleted": [{"id", "name", "when", "voice"}]}

A picture you gave one is ai-voice-pictures\\<id>.png beside it (picture_path).
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path

from soundboard.sounds import library
from soundboard.core.userdata import trash

log = logging.getLogger(__name__)

FILE_NAME = "ai-voices.json"
PICTURES = "ai-voice-pictures"
VERSION = 1
MAX_NAME = 24
MAX_TEXT = 200
MAX_VOICES = 50
KEEP_DAYS = trash.KEEP_DAYS
KIND = "ai-voice"           # the bin's kind (ui.deleted.DeletedDialog lists one kind)
MY_PREFIX = "my-"           # your own voices' ids
FORMANT = (-2.0, 2.0)
PITCH_HZ = (60, 400)

_FIELDS = ("id", "name", "emoji", "description", "about", "tags", "mix", "formant",
           "pitch_hz")


def _v(vid, name, emoji, description, about, tags, mix, formant, pitch_hz) -> dict:
    return dict(zip(_FIELDS, (vid, name, emoji, description, about, tags, mix,
                              formant, pitch_hz)))


# the same voices, in the same order, as addons/ai-voices/voices.json (a test checks)
BUILT_IN = [
    _v("bear", "Bear", "🐻", "A big, deep voice.",
       "A big man with a deep, heavy voice. Good for a tough guy, a boss or a gentle giant.",
       ["Man"], [[171, 0.5], [60, 0.25], [85, 0.25]], -1.0, 88),
    _v("duke", "Duke", "🎩", "Older and gravelly.",
       "An older man with a low, gravelly voice. Good for a grandad, a wizard or a "
       "grumpy shopkeeper.",
       ["Man"], [[151, 0.5], [85, 0.25], [80, 0.25]], -1.5, 96),
    _v("brick", "Brick", "🧱", "Gruff and grounded.",
       "A rough, hard-edged man's voice with some grit in it. Good for soldiers, bouncers "
       "and grumpy characters.",
       ["Man"], [[156, 0.5], [80, 0.25], [151, 0.25]], -0.5, 100),
    _v("max", "Max", "🧢", "An everyday guy.",
       "An ordinary grown man. The safest pick if you just want to sound like somebody "
       "else.",
       ["Man"], [[188, 0.5], [80, 0.25], [5, 0.25]], 0.0, 118),
    _v("riley", "Riley", "🎮", "A young guy.",
       "A lighter, younger man's voice, like someone in their late teens or early "
       "twenties.",
       ["Man"], [[5, 0.5], [80, 0.25], [188, 0.25]], 0.5, 140),
    _v("atlas", "Atlas", "🎬", "A smooth, deep storyteller.",
       "A calm, rich, deep man's voice, like a film trailer or a documentary. Good for "
       "narrating, a wise king or a game announcer.",
       ["Man"], [[85, 0.5], [171, 0.25], [188, 0.25]], -0.5, 105),
    _v("sarge", "Sarge", "🪖", "Loud and barking.",
       "A hard, punchy man's voice made for shouting orders. Good for a drill sergeant, "
       "a coach or an angry boss.",
       ["Man"], [[156, 0.5], [60, 0.25], [5, 0.25]], -0.5, 128),
    _v("moose", "Moose", "🦌", "A huge, booming voice.",
       "A giant of a man with a big, open, booming voice, deeper than Bear. Good for a "
       "friendly giant, a lumberjack or a big boss.",
       ["Man"], [[189, 0.5], [151, 0.5]], 0.0, 74),
    _v("bjorn", "Bjorn", "🪓", "Deep and rugged.",
       "A deep, rugged man's voice with a lot of chest. Good for a Viking, a warrior or "
       "a tough captain.",
       ["Man"], [[24, 0.5], [118, 0.5]], -0.5, 80),
    _v("hank", "Hank", "🤠", "Low and laid-back.",
       "A low, relaxed man's voice with some weight to it. Good for a cowboy, a trucker "
       "or a calm old pro.",
       ["Man"], [[109, 0.5], [147, 0.25], [22, 0.25]], -1.0, 113),
    _v("finn", "Finn", "⚓", "Bold with a rough edge.",
       "A strong man's voice with a rough edge, a little higher than Hank. Good for a "
       "pirate, a sailor or a loud adventurer.",
       ["Man"], [[96, 0.5], [188, 0.5]], -1.0, 137),
    _v("river", "River", "🌊", "Somewhere in between.",
       "Sits between a man's and a woman's voice, so it's hard to tell which. Good if "
       "you'd rather not be either.",
       ["Either"], [[80, 0.5], [29, 0.5]], 0.5, 160),
    _v("ivy", "Ivy", "🍂", "A husky woman's voice.",
       "A woman with a low, slightly husky voice. Sounds older and cooler than Sage.",
       ["Woman"], [[108, 0.5], [141, 0.25], [27, 0.25]], -0.5, 160),
    _v("sage", "Sage", "🌿", "A calm, low woman's voice.",
       "A grown woman with a calm, steady, low voice. Sounds relaxed and sure of herself.",
       ["Woman"], [[127, 0.5], [29, 0.25], [108, 0.25]], 0.0, 180),
    _v("nova", "Nova", "✨", "A clear, soft woman's voice.",
       "A woman with a clear, soft voice. The everyday pick if you want to sound like a "
       "woman.",
       ["Woman"], [[27, 0.5], [136, 0.25], [53, 0.25]], 0.0, 215),
    _v("pixie", "Pixie", "🧚", "Light and young-sounding.",
       "A light, high, young-sounding voice. Good for cheerful or cartoon-like characters.",
       ["Woman"], [[18, 0.5], [110, 0.25], [141, 0.25]], 1.0, 265),
    _v("nana", "Nana", "👵", "An older woman's voice.",
       "A grandma's voice: a little lower and softer than a young woman's. Good for a "
       "kind granny, a witch or an old shopkeeper.",
       ["Woman"], [[141, 0.5], [127, 0.25], [108, 0.25]], -1.0, 190),
    _v("zoe", "Zoe", "🎧", "A young woman's voice.",
       "A bright, younger woman's voice, like someone in their late teens or early "
       "twenties.",
       ["Woman"], [[53, 0.5], [18, 0.25], [136, 0.25]], 0.5, 235),
    _v("onyx", "Onyx", "🖤", "A very low woman's voice.",
       "A woman with a deep, dark, smoky voice, lower than Ivy. Good for a villain, a "
       "spy or a mysterious stranger.",
       ["Woman"], [[29, 0.5], [108, 0.25], [141, 0.25]], -1.5, 135),
    _v("luna", "Luna", "🚀", "Bright and clear.",
       "A clear, lively young woman's voice. Good for a pilot, a hero or a friendly "
       "guide.",
       ["Woman"], [[112, 0.5], [128, 0.5]], 1.0, 199),
    _v("vera", "Vera", "🎷", "Warm and rich.",
       "A warm, full woman's voice with some depth to it. Good for a singer, a host or a "
       "confident boss.",
       ["Woman"], [[51, 0.5], [170, 0.5]], -1.0, 200),
    _v("poppy", "Poppy", "🎈", "Bubbly and upbeat.",
       "A cheerful, bouncy young woman's voice. Good for an excited friend, a streamer or "
       "a cheerful sidekick.",
       ["Woman"], [[93, 0.5], [17, 0.25], [3, 0.25]], 1.0, 229),
    _v("willow", "Willow", "🍃", "Soft and gentle.",
       "A soft, gentle woman's voice. Good for an elf, a healer or a calm storyteller.",
       ["Woman"], [[196, 0.5], [120, 0.5]], -0.5, 230),
    _v("hazel", "Hazel", "🧹", "High but full.",
       "A higher woman's voice with an older, fuller tone. Good for a witch, a teacher or "
       "a fussy aunt.",
       ["Woman"], [[68, 0.5], [184, 0.5]], -1.0, 244),
    _v("daisy", "Daisy", "🌻", "Sweet and sunny.",
       "A sweet, friendly young woman's voice. Good for a farm girl, a shopkeeper or a "
       "kind neighbour.",
       ["Woman"], [[18, 0.5], [2, 0.25], [133, 0.25]], 0.0, 251),
    _v("squeak", "Squeak", "🐿️", "A tiny cartoon voice.",
       "Very high and squeaky, like a chipmunk or a cartoon sidekick. Just for fun: "
       "nobody will think it's real.",
       ["Cartoon"], [[18, 0.5], [110, 0.5]], 2.0, 360),
    _v("bean", "Bean", "🧃", "A little kid.",
       "A high, small voice like a young child. Higher than Pixie, not as squeaky as "
       "Squeak.",
       ["Cartoon"], [[110, 0.5], [18, 0.25], [5, 0.25]], 1.5, 300),
    _v("milo", "Milo", "🧸", "A small, soft kid.",
       "A high, young voice like a kid, a bit softer and rounder than Bean.",
       ["Cartoon"], [[196, 0.5], [167, 0.5]], 0.5, 287),
    _v("kiwi", "Kiwi", "🦜", "Chirpy and high.",
       "A very high, chirpy voice, a step below Squeak. Good for a parrot, a sprite or a "
       "cartoon pet.",
       ["Cartoon"], [[196, 0.5], [193, 0.25], [174, 0.25]], -0.5, 298),
    _v("titan", "Titan", "🗿", "A huge, rumbling voice.",
       "Deeper than anyone really talks: a giant, an ogre or a monster. Best for laughs "
       "and villains, not for passing as a real person.",
       ["Monster"], [[60, 0.5], [85, 0.25], [171, 0.25]], -2.0, 72),
    _v("kodiak", "Kodiak", "🐺", "Low and weathered.",
       "A weathered, low man's voice with a dry, steady rumble. Good for a tracker, a "
       "bounty hunter or a lone wolf.",
       ["Man"], [[46, 0.5], [130, 0.25], [198, 0.25]], -1.0, 84),
    _v("bruno", "Bruno", "🥊", "Heavy and punchy.",
       "A thick, heavy man's voice with a tough street edge. Good for a bodyguard, a "
       "boxer or a gruff henchman.",
       ["Man"], [[12, 0.5], [183, 0.5]], -1.0, 92),
    _v("arthur", "Arthur", "📜", "Warm, older storyteller.",
       "A warm, measured older man's voice with a calm cadence. Good for a scholar, a "
       "mentor or a fireside narrator.",
       ["Man"], [[199, 0.5], [175, 0.25], [39, 0.25]], -0.5, 102),
    _v("cole", "Cole", "🎸", "Smooth and easygoing.",
       "A relaxed, smooth baritone with a friendly warmth. Good for a radio host, a "
       "traveller or an easygoing friend.",
       ["Man"], [[135, 0.5], [168, 0.25], [49, 0.25]], 0.0, 110),
    _v("vance", "Vance", "🕶️", "Sharp and dry.",
       "A crisp, cool man's voice with a dry edge. Good for a detective, a mastermind or "
       "a smooth villain.",
       ["Man"], [[144, 0.5], [134, 0.5]], -0.5, 116),
    _v("leo", "Leo", "⚡", "Upbeat young guy.",
       "A bright, energetic young man's voice with lots of spark. Good for a hero, a "
       "sidekick or an excited teammate.",
       ["Man"], [[23, 0.5], [73, 0.5]], 0.5, 134),
    _v("toby", "Toby", "🛹", "Light and quick.",
       "A high, light young guy's voice, a touch brighter than Riley. Good for a teen, a "
       "scout or a fast-talking rogue.",
       ["Man"], [[23, 0.5], [173, 0.25], [62, 0.25]], 1.0, 148),
    _v("ash", "Ash", "🌫️", "Cool and neutral.",
       "A calm, low-middle voice that doesn't lean man or woman. Good for a mysterious "
       "wanderer or a quiet hacker.",
       ["Either"], [[82, 0.5], [88, 0.5]], 0.0, 152),
    _v("sky", "Sky", "☁️", "Light and in-between.",
       "A bright, airy voice sitting gently between men's and women's voices. Good for a "
       "spirit, a mage or a friendly AI.",
       ["Either"], [[33, 0.5], [139, 0.25], [1, 0.25]], 0.5, 172),
    _v("raven", "Raven", "🪶", "Low and cool.",
       "A cool, low woman's voice with a dry, smoky edge. Good for an assassin, a rebel "
       "or a sharp-tongued antihero.",
       ["Woman"], [[20, 0.5], [126, 0.5]], -1.0, 148),
    _v("margo", "Margo", "🎭", "Rich and commanding.",
       "A bold, full-voiced woman with a steady, commanding presence. Good for a captain, "
       "a queen or a sharp boss.",
       ["Woman"], [[42, 0.5], [98, 0.5]], -0.5, 170),
    _v("claire", "Claire", "🎙️", "Crisp and clear.",
       "A clean, articulate woman's voice with a broadcast-ready tone. Good for a "
       "reporter, an announcer or a calm guide.",
       ["Woman"], [[77, 0.5], [90, 0.5]], 0.0, 195),
    _v("ruby", "Ruby", "🔥", "Bold and lively.",
       "A fiery, expressive woman's voice with plenty of punch. Good for a fighter, a "
       "pirate captain or a fierce rival.",
       ["Woman"], [[38, 0.5], [113, 0.25], [6, 0.25]], 0.0, 208),
    _v("faye", "Faye", "🌙", "Airy and dreamy.",
       "A light, gentle woman's voice with a soft, dreamy quality. Good for a fairy, a "
       "mystic or a quiet narrator.",
       ["Woman"], [[35, 0.5], [65, 0.5]], 0.5, 222),
    _v("chloe", "Chloe", "🎀", "Bright and chatty.",
       "A peppy, bright young woman's voice with an upbeat bounce. Good for a streamer, a "
       "best friend or a cheerful guide.",
       ["Woman"], [[44, 0.5], [195, 0.5]], 0.5, 240),
    _v("pip", "Pip", "🌟", "Sparkly and high.",
       "A high, lively young woman's voice full of energy. Good for a plucky adventurer "
       "or an excited sidekick.",
       ["Woman"], [[83, 0.5], [92, 0.5]], 1.0, 258),
    _v("ziggy", "Ziggy", "🤡", "Zany and bouncy.",
       "A quirky, bright cartoon voice with a playful bounce. Good for a jester, a goblin "
       "pal or a wacky sidekick.",
       ["Cartoon"], [[21, 0.5], [124, 0.5]], 1.5, 315),
    _v("pebble", "Pebble", "🐣", "Tiny and cute.",
       "A very small, sweet cartoon voice, softer than Squeak. Good for a tiny creature, "
       "a mascot or a cartoon pet.",
       ["Cartoon"], [[92, 0.5], [33, 0.25], [83, 0.25]], 2.0, 340),
    _v("grimm", "Grimm", "💀", "Dark and raspy.",
       "A low, menacing, raspy voice with a dark edge. Good for a lich, a shadow villain "
       "or a creepy dungeon boss.",
       ["Monster"], [[28, 0.5], [130, 0.25], [46, 0.25]], -2.0, 78),
    _v("drake", "Drake", "🐉", "Ancient and booming.",
       "A massive, resonant monster voice with heavy weight behind every word. Good for a "
       "dragon, a demon king or a colossus.",
       ["Monster"], [[198, 0.5], [12, 0.25], [199, 0.25]], -2.0, 66),
]
BUILT_IN_IDS = frozenset(v["id"] for v in BUILT_IN)

PITCH_WORDS = ((80, "Rumbling"), (95, "Very deep"), (125, "Low"), (150, "Medium-low"),
               (175, "Medium"), (200, "Medium-high"), (240, "Fairly high"), (300, "High"),
               (10 ** 6, "Very high"))


def pitch_word(hz) -> str:
    """How high a voice sits, in a word, from its pitch_hz."""
    try:
        hz = float(hz)
    except (TypeError, ValueError):
        return ""
    if hz <= 0:
        return ""
    return next(w for top, w in PITCH_WORDS if hz < top)


# All voices' filters: who it sounds like (from its tags)
# (the window has the words for them, in the app's language)
WHO = ("men", "women", "other")


def who(voice: dict) -> str:
    """'men', 'women' or 'other' (in between, cartoon, monster, untagged)."""
    tags = {str(t).lower() for t in voice.get("tags", []) if isinstance(t, str)}
    return "men" if "man" in tags else "women" if "woman" in tags else "other"


def tag_line(voice: dict) -> str:
    """'Man · Low' / 'Woman · Higher' / 'Your voice · Middle'."""
    tags = [str(t) for t in voice.get("tags", []) if isinstance(t, str)][:3]
    if is_mine(voice):
        tags = ["Your voice"] + tags
    word = pitch_word(voice.get("pitch_hz"))
    return " · ".join(tags + ([word] if word else []))


def is_mine(voice: dict) -> bool:
    return str(voice.get("id", "")).startswith(MY_PREFIX)


def clean_name(name) -> str:
    return " ".join(str(name or "").split())[:MAX_NAME].strip()


def clean_text(text, limit: int = MAX_TEXT) -> str:
    return " ".join(str(text or "").split())[:limit].strip()


def clean_voice(raw, speakers: set[int] | None = None) -> dict | None:
    """A voice from a file or the editor, every field the right type and in range,
    or None if it can't be one (no name, no usable speakers). `speakers`: the
    speakers the model has (others are dropped from the mix)."""
    if not isinstance(raw, dict):
        return None
    vid = raw.get("id")
    name = clean_name(raw.get("name"))
    if not isinstance(vid, str) or not vid or len(vid) > 40 or not name:
        return None
    mix = []
    for pair in raw.get("mix", []) if isinstance(raw.get("mix"), list) else ():
        if not isinstance(pair, (list, tuple)) or len(pair) != 2 \
                or any(isinstance(x, bool) for x in pair):
            continue
        try:
            s, w = int(pair[0]), float(pair[1])
        except (TypeError, ValueError, OverflowError):
            continue
        if w > 0 and w == w and (speakers is None or s in speakers):
            mix.append([s, round(min(w, 1.0), 4)])
    if not mix:
        return None
    try:
        formant = float(raw.get("formant", 0.0))
        hz = float(raw.get("pitch_hz", 150))
    except (TypeError, ValueError):
        formant, hz = 0.0, 150.0
    formant = formant if formant == formant else 0.0
    hz = hz if hz == hz else 150.0
    emoji = str(raw.get("emoji") or "")[:4]
    tags = [clean_text(t, 16) for t in raw.get("tags", [])
            if isinstance(t, str) and clean_text(t, 16)][:3] \
        if isinstance(raw.get("tags"), list) else []
    out = {"id": vid, "name": name, "emoji": emoji,
           "description": clean_text(raw.get("description")),
           "about": clean_text(raw.get("about"), 400), "tags": tags, "mix": mix,
           "formant": round(min(max(formant, FORMANT[0]), FORMANT[1]) * 2) / 2,
           "pitch_hz": int(round(min(max(hz, PITCH_HZ[0]), PITCH_HZ[1])))}
    r = raw.get("recipe")      # your own voice: what the editor made it from
    if isinstance(r, dict) and isinstance(r.get("base"), str):
        try:
            amount = min(max(float(r.get("amount", 0.0)), 0.0), 0.5)
        except (TypeError, ValueError):
            amount = 0.0
        out["recipe"] = {"base": r["base"][:40],
                         "other": str(r.get("other") or "")[:40], "amount": amount}
    return out


def blend(base: dict, other: dict | None = None, amount: float = 0.0) -> list[list]:
    """`base`'s speaker mix with `amount` (0..1) of `other`'s mixed in."""
    a = min(max(float(amount), 0.0), 1.0) if other else 0.0
    out: dict[int, float] = {}
    for voice, share in ((base, 1.0 - a), (other or {}, a)):
        total = sum(float(w) for _s, w in voice.get("mix", [])) or 1.0
        for s, w in voice.get("mix", []):
            out[int(s)] = out.get(int(s), 0.0) + share * float(w) / total
    return [[s, round(w, 4)] for s, w in sorted(out.items(), key=lambda sw: -sw[1])
            if w > 0.0005]


def new_id() -> str:
    return f"{MY_PREFIX}{uuid.uuid4().hex[:10]}"


# ---------------------------------------------------------------- the add-on's list

# each model looked into: its folder -> (its file's time and size, the speakers in it)
_looked: dict[Path, tuple[tuple[int, int], set[int]]] = {}


def _model_stamp(folder: Path) -> tuple[int, int] | None:
    """The model file's time and size (another one after an update), None without one."""
    try:
        st = (folder / "model" / "voices.npz").stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def model_speakers(folder: Path) -> set[int] | None:
    """The speakers the installed model has (its voices.npz), None if unreadable. Reads
    the file, so never on the UI thread: on a slow disk that froze the window for
    seconds. They're remembered for known_speakers until the file changes."""
    stamp = _model_stamp(folder)
    if stamp is None:
        return None
    try:
        import numpy as np
        with np.load(folder / "model" / "voices.npz") as tab:
            speakers = {int(s) for s in tab["ids"]}
    except Exception:  # noqa: BLE001 - damaged, or not a model at all
        return None
    _looked[folder] = stamp, speakers
    return speakers


def known_speakers(folder: Path) -> set[int] | None:
    """The installed model's speakers if model_speakers has read them, else None."""
    looked = _looked.get(folder)
    return looked[1] if looked is not None and looked[0] == _model_stamp(folder) else None


def not_looked(folder: Path) -> bool:
    """There's a model here that model_speakers hasn't read (or couldn't)."""
    return _model_stamp(folder) is not None and known_speakers(folder) is None


def sync(folder: Path, mine: list[dict], write: bool = True) -> list[dict]:
    """Write the built-in voices and `mine` into the add-on's voices.json (its own
    voices that aren't either are kept, after them), leaving out any voice whose
    speakers the installed model doesn't have. (It never opens the model itself, so the
    UI thread may call it: until model_speakers has read that on a worker, the speakers
    the listed voices use are the ones known to be there.) Returns the list now there;
    the file as it was (or []) if it can't be read or written. With `write` False (a
    copy shipped with the app, which is never written to) the file's voices and
    `mine` after them: its helper reads yours from your file (helper_env)."""
    path = folder / "voices.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("voices"), list):
            raise ValueError("no voices list")
    except (OSError, ValueError):
        return []
    have = [v for v in data["voices"] if isinstance(v, dict) and isinstance(v.get("id"), str)
            and v.get("name")]
    speakers = known_speakers(folder)
    if speakers is None:     # not looked inside the model: only speakers it's known to have
        speakers = {int(s) for v in have for s, _w in v.get("mix", [])
                    if isinstance(s, (int, float))}

    def usable(voices):
        for raw in voices:
            v = clean_voice(raw, speakers)
            if v is not None and len(v["mix"]) == len(raw.get("mix", [])):  # every speaker
                yield v

    if not write:   # its voices.json can list voices a newer model has: leave those out
        have = [v for v in have if all(isinstance(s, (int, float)) and int(s) in speakers
                                       for s, _w in v.get("mix", []))]
        ids = {v["id"] for v in have}
        return have + [v for v in usable(mine) if is_mine(v) and v["id"] not in ids]
    want, seen = [], set()
    for v in usable(BUILT_IN + list(mine)):
        if v["id"] not in seen:
            seen.add(v["id"])
            want.append(v)
    want += [v for v in have if v["id"] not in seen and not is_mine(v)]
    if want != have:
        data["voices"] = want
        try:
            library.atomic_write_text(
                path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        except OSError:
            log.warning("couldn't update %s", path, exc_info=True)
            return have
    return want


# ---------------------------------------------------------------- your own voices

def path() -> Path:
    return library.APP_DIR / FILE_NAME


def picture_path(vid: str) -> Path:
    """Your voice's own picture for its card (optional): a square PNG by its id."""
    return library.APP_DIR / PICTURES / f"{vid}.png"


class Store:
    """Your own AI voices and the bin. Every change is written straight away. If the
    file couldn't be read (locked by an antivirus or OneDrive) nothing is written over
    it this run."""

    KEEP_DAYS = KEEP_DAYS   # for ui.deleted.DeletedDialog, like trash's

    def __init__(self):
        self.voices: list[dict] = []
        self.deleted: list[trash.Item] = []
        self.writable = True
        self.reload()

    def reload(self):
        self.voices, self.deleted, self.writable = [], [], True
        try:
            raw = json.loads(path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except ValueError:
            log.warning("couldn't read %s; setting it aside", path(), exc_info=True)
            try:
                path().replace(path().with_name(
                    f"{FILE_NAME}.broken-{time.strftime('%Y%m%d-%H%M%S')}"))
            except OSError:
                self.writable = False
            return
        except OSError:
            log.warning("couldn't read %s", path(), exc_info=True)
            self.writable = False
            return
        raw = raw if isinstance(raw, dict) else {}
        seen = set()
        for d in raw.get("voices", []) if isinstance(raw.get("voices"), list) else ():
            v = clean_voice(d)
            if v is not None and is_mine(v) and v["id"] not in seen:
                seen.add(v["id"])
                self.voices.append(v)
        self.voices = self.voices[:MAX_VOICES]
        for d in raw.get("deleted", []) if isinstance(raw.get("deleted"), list) else ():
            v = clean_voice(d.get("voice")) if isinstance(d, dict) else None
            if v is None:
                continue
            try:
                self.deleted.append(trash.Item(str(d["id"]), KIND, v["name"],
                                               float(d.get("when", 0)), {"voice": v}))
            except (KeyError, TypeError, ValueError):
                continue
        self._prune()

    def save(self) -> bool:
        if not self.writable:
            log.warning("not saving %s: it couldn't be read at startup", path())
            return False
        self._prune()
        data = {"version": VERSION, "voices": self.voices,
                "deleted": [{"id": i.id, "name": i.name, "when": i.when,
                             "voice": i.data.get("voice", {})} for i in self.deleted]}
        try:
            path().parent.mkdir(parents=True, exist_ok=True)
            library.atomic_write_text(path(), json.dumps(data, indent=1, ensure_ascii=False))
            return True
        except OSError:
            log.exception("couldn't save %s", path())
            return False

    def _prune(self):
        cutoff = time.time() - KEEP_DAYS * 86400
        self.deleted = [i for i in self.deleted if i.when >= cutoff][-trash.MAX_ITEMS:]

    def full(self) -> bool:
        return len(self.voices) >= MAX_VOICES

    def get(self, vid: str) -> dict | None:
        return next((v for v in self.voices if v["id"] == vid), None)

    def put(self, voice: dict) -> dict | None:
        """Add or replace (keeping its place) one of your voices. Returns it as kept."""
        v = clean_voice(voice)
        if v is None or not is_mine(v):
            return None
        i = next((k for k, o in enumerate(self.voices) if o["id"] == v["id"]), None)
        if i is None:
            if self.full():
                return None
            self.voices.append(v)
        else:
            self.voices[i] = v
        self.save()
        return v

    def remove(self, vid: str) -> trash.Item | None:
        """Into the bin. Returns its bin entry, for Undo."""
        v = self.get(vid)
        if v is None:
            return None
        index = self.voices.index(v)
        self.voices.remove(v)
        item = trash.Item(uuid.uuid4().hex[:12], KIND, v["name"], time.time(),
                          {"voice": v}, index)
        self.deleted.append(item)
        self.save()
        return item

    def restore(self, item: trash.Item) -> dict | None:
        """Put a taken-out bin entry back where it was. Returns the voice."""
        v = clean_voice(item.data.get("voice"))
        if v is None or not is_mine(v):
            return None
        if self.get(v["id"]) is not None:
            v["id"] = new_id()
        at = min(max(item.index if item.index is not None else len(self.voices), 0),
                 len(self.voices))
        self.voices.insert(at, v)
        self.save()
        return v

    # (shaped like soundboard.core.userdata.trash, for ui.deleted.DeletedDialog)
    def items(self, kind: str | None = None) -> list[trash.Item]:
        return [i for i in reversed(self.deleted) if kind in (None, KIND)]

    def take(self, item_id: str) -> trash.Item | None:
        item = next((i for i in self.deleted if i.id == item_id), None)
        if item is not None:
            self.deleted.remove(item)
            self.save()
        return item

    def forget(self, item_id: str) -> None:
        item = self.take(item_id)
        vid = str((item.data.get("voice") or {}).get("id", "")) if item else ""
        if vid and self.get(vid) is None:     # deleted for good: its picture too
            try:
                picture_path(vid).unlink(missing_ok=True)
            except OSError:
                log.warning("couldn't delete %s", picture_path(vid), exc_info=True)
