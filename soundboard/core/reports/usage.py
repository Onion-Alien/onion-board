"""The anonymous usage count: how many people use Onion Board, and which versions.

Once a day the installed app sends one "still here" to the project's own server: the
version number and a short tag made from a random ID on this PC (the ID itself stays
here), so the same person isn't counted twice and we can follow how people use the app over time
(which tabs, which versions, whether they come back) to see what to improve.
Also one `installed` from the installer's last step on a new install, then a one-off
"first start" (with where they
heard about the app, if they picked it on the installer's last page), and "updated" when
*Update now* installs a new version. With the daily one: which tabs were opened since the
last one (their names only). Soon after a start: how many problems there were since the
last send, as counts, never the report itself: a crash report or a freeze saved
(`crash/<version>`, `error/<version>`, `freeze/<version>`, with the error's type and
the file and line of this app's own code it happened in, e.g. `error/1.9.8/KeyError@
engine/playback/engine.py:1090`; also the line that called it and the library function it
was raised or stuck in, and for a freeze how long it lasted and whether the window or
another thread was busy:
never its message or anything else from the report), an error the app caught itself and
showed as a warning instead of crashing (`warned/<version>/<type>@<soundboard/…py:line>`
from `warned()`, the type and the deepest line of our own code it came from, never the
message), a failure its fixed reason (FEATURES) only calls "other" or "timed out", with what
was known where it failed (`failed/<version>/dl-other/ExtractorError/http-410`: the
error's type and our own line, a web status, a Windows error or exit number, or which
wait ran out; failed()), or the last run ending without the app closing itself
(`unclean-exit/<version>/<why>`: a hard crash, ended in Task Manager, a power cut;
exitwatch.py works out which, on this PC), or a run that died before it even started
(`startup-failed/<version>` when the breadcrumb bootmark.py leaves in main.py is still
there the next time, with the native stacks or Windows' own error for it when either is
there). Past MAX_PROBLEMS in one send, one `problems-dropped/<bucket>` says roughly
how many more. On the first start of a new version, `updated/<from>-to-<to>` (so an
update that never finished shows up as an *Update now* without one). One-off events
wait in config.json until a send takes them; at a real quit, what waits (those, and
the tabs and features used since the last daily count) is sent then, so the last
day before someone stops using the app isn't lost (at_quit). And
`uninstall/<version>` when the uninstaller removes it.
With the daily one, a rough picture of how it's used, each as a bucket or a name from a
fixed list: how long ago it was installed (`age/days-2-7`), where sounds go
(`route/mic`), how many sounds the board has and how many were played since the last
one (`sounds/11-50`, `played/1-10`), how long the app was open since then
(`open/1-3h`), how many sounds were fetched from a link or a web search since then
(`downloads/2-5`), how many times it was started since then (`launches/2-5`), the system
(`os/win11`, `os/win10`), the language it's showing and whether it was picked
(`lang/de/picked`, `lang/en/default`), Windows' own language as one the app ships
(`lang-windows/de`: lang_tags()), its theme (`theme/dark`: a
built-in theme's name, else `other`), how many achievements were earned
(`achievements/3-5`) and their score (`ach-score/51-150`), and which features
were used since then (`used/voice-changer`, `used/more-tabs-added-radio`: the names
in FEATURES only; for the Triggers tab, the names the Onion Watch add-on passes to
triggershost.BoardHost.count, as `used/triggers-mode-colour`). A use is only noted
on this PC (used()); it goes with the next daily count, as a yes for that name, never
how many times. And once each,
the first steps of a new install (`step/added-sound`, `step/played-sound`,
`step/sent-to-others`), to see where new people get stuck; never for a copy that was
counted before these existed. Also once each, switching on a tab a new user starts
without (`step/added-radio-tab`, `-apps-`, `-triggers-`): sent when it happens, since
a tab opened after the first daily count waits a day, and most people trying the app
never send that one.
And when someone answers *Send feedback*'s "What would you improve?", their picks
(`improve/sounds`: names from IMPROVE only, sent with a tag from a one-off random ID, not
this PC's), the follow-up ticks under a pick (`improve/sounds/memes`: IMPROVE_MORE only),
and what they typed under Other or Fewer bugs as dashed
words (`improve/other/more-anime-sounds`), with email addresses, links and long numbers
taken out first.
And when someone answers *Enjoying Onion Board?* (asked after real use, a few times at most:
enjoy.py), a `feedback` event with their thumb (`what`: positive, negative) and what
they typed under it (`said`, other_tag), plus `shown` and `dismissed` to see how many
answer, and after a thumb down which button they pressed on the uninstall card
(`uninstall-shown`, then `uninstall-yes`, `uninstall-keep` or `uninstall-dismissed`),
with a one-off random ID like the improve picks.
And with the daily one, only for a streamer who ticked the Twitch card's "Let the Onion
Board developer see this channel's name" (off until then) and only while connected, that
channel's Twitch login (`twitch-channel/<login>`).
Nothing else: no name, sounds, settings, devices, games or IP address in the message
(the server sees the connection's address like any site does, and doesn't keep it).

On unless switched off: the installer's "Count me in" box, or Settings > Privacy &
security > Usage count (soundboard.online.network.net, so it also obeys Offline mode, a proxy and
Tor). Copies from before it existed start with it off: they were installed as an app
that sent nothing. A copy running from source never sends anything, and neither does
one on a PC with ONIONBOARD_NO_STATS set (the developer's own PCs and test VMs)."""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from threading import Lock

from soundboard import __version__, i18n
from soundboard.core.community import achievements, enjoy
from soundboard.core.reports import usageevents
from soundboard.core.reports.usageevents import (CLOSING, DAILY, event, FEATURE_ON,  # noqa: F401  (usage.X keeps working)
                                                 FEATURE_USED, merged, older, place, RUN, RUN_READY,
                                                 set_context, TAB, TIMING)
from soundboard.core.runtime import quitclock
from soundboard.core.reports.usagetrace import exc_trace, thread_tag
from soundboard.core.reports.usagereports import (ALL_HELD_MARK, BUSY, GC_SWEEP_MARK,  # noqa: F401  (usage.X keeps working)
                                                  IN_DIALOG_MARK, mark_running, mark_stopped,
                                                  MAX_PROBLEMS, MEM_HIGH, NO_TRACE, PAGING_PER_S,
                                                  problems, RUNNING, startup_failed, VERSION_RE,
                                                  _ANY_FRAME, _blocked_in, _busy, _error_attrs,
                                                  _ERROR_TYPE, _error_type, _frames, _freeze_attrs,
                                                  _INNER, _lasted, _memory, _OUR_FILE, _OUR_FRAME,
                                                  _ours, _report_event, _tb_frames, _tb_where,
                                                  _where)
from soundboard.core.reports.usagetags import (ach_bucket, ach_tag, age_bucket, bucket, DL_SITES,  # noqa: F401  (usage.X keeps working)
                                               download_bucket, download_site, HEARD, HEARD_ALIASES,
                                               HEARD_MAX, heard_tag, launch_bucket, open_bucket,
                                               os_tag, OTHER_MAX, other_tag, score_bucket,
                                               theme_tag, user_tag, _DL_HOSTS, _wordlike)
from soundboard.online.network import net, netlog
from soundboard.core.reports.usagenames import (ADDONS, ADDON_FAILS, AI_SERVICES, AI_VOICES,  # noqa: F401
                                                APPS_BUILT_IN, AUTOPLAY_EVENTS, AUTOPLAY_PRESETS,
                                                AUTOPLAY_WHEN, BUGS_MAX, BUN_GAMES, CLIP_ACTIONS,
                                                DAY_S, DL_FAILS, FEATURES, IMPROVE, IMPROVE_MORE,
                                                LANG_RE, LIVE_CONTROLS, LIVE_PRESETS, LIVE_TABS,
                                                MIC_FAILS, MIC_KINDS, MIC_NO_LOAD, MIC_NOT_RUNNING,
                                                MIC_RAISED, MIC_STUCK, MIC_TESTS, MIC_UNSTARTED,
                                                OVERLAY_BUTTONS, OWN_VOICE, PACKS, PHONE_PARTS,
                                                PRESS_MODES, RECOVERY, RECOVERY_FAILS, ROUTES,
                                                SETTINGS_PAGES, SPLASH_RARES, STEPS, STORE_SITES,
                                                TABS, TRIGGERS_FEATURES,
                                                TWITCH_LOGIN_RE, VOICES, VOICE_DESCRIBE_FAILS,
                                                VOICE_IMPORT_KINDS, VOICE_SERVERS, VOICE_TABS,
                                                VOICE_TRAIN_FAILS, WINDOW_SIZES)

log = logging.getLogger(__name__)

# its switch in Settings > Privacy & security (soundboard.online.network.net)
FEATURE = "usage_stats"
# the project's own server; "" sends nothing. No key: one in a public repo would stop no one,
# so the server limits what a send can be and how many it takes (SECURITY.md).
ENDPOINT = "https://onion-board-count.onion-alien.workers.dev/v2/events"
EVERY_S = 24 * 3600
TIMEOUT_S = 15


def enabled() -> bool:
    """Could anything be sent at all: the installed app, with a server, not on a dev PC."""
    return (bool(ENDPOINT) and bool(getattr(sys, "frozen", False))
            and not os.environ.get("ONIONBOARD_NO_STATS"))


def allowed() -> bool:
    """May anything of the count go, or pile up for later: its switch is on, and not Offline
    mode. Everything that goes by Count me in asks this, never net itself, which only hears
    of the switch once the opt-out has gone (switched_off): opt_out alone asks net."""
    return not _unticked and net.allowed(FEATURE)


def _off(cfg) -> bool:
    """The count's switch is off (or Offline mode is on). Also true the moment the switch
    is saved off, before net is told (the opt-out request runs first): a timer or the quit
    could send with the install ID meanwhile."""
    off = cfg.net_off if isinstance(cfg.net_off, list) else []
    return not allowed() or FEATURE in off


def install_id(cfg) -> str:
    """This PC's random ID (made once, kept in config.json)."""
    if not cfg.stats_id:
        cfg.stats_id = uuid.uuid4().hex
    return cfg.stats_id


def due(sent: float, now: float) -> bool:
    """Is the daily count due: a new day on this PC's clock since the last one, or a
    whole day gone by. By the calendar, not 24 hours: someone who used it at 8 pm
    and again at 6 pm the next day counts on both days (with a 24-hour rule the
    second day went with the third, and looked like a day off)."""
    if now - sent >= EVERY_S:
        return True
    return now > sent and time.localtime(now)[:3] != time.localtime(sent)[:3]


def hits(cfg, now: float, one: dict | None = None, extra=()) -> list[dict]:
    """What a send would say: the daily event for this version if one is due (with
    "first_start" the first time ever, the tabs opened and the features used since the last
    one), or the one event `one`. `extra` (problem events) go now, due or not."""
    install_id(cfg)
    if one:
        return [one]
    out = list(extra)
    if not due(cfg.stats_sent, now):
        return out
    attrs, on = about(cfg, now)
    out.insert(0, event(DAILY, at=now, **attrs))
    if not cfg.stats_sent and not cfg.stats_first_sent:   # a quick quit may have sent it
        out.append(event("first_start", at=now, heard=heard_tag(cfg.stats_heard)))
    out += [event(TAB, at=now, tab=t) for t in cfg.stats_tabs if t in TABS]
    uses = _feature_uses(cfg)
    out += [event(FEATURE_USED, at=now, count=uses[k], feature=k) for k in FEATURES if k in uses]
    out += [event(FEATURE_ON, at=now, feature=k) for k in FEATURES if k in on and k not in uses]
    login = cfg.twitch_login
    if cfg.twitch_share and cfg.twitch_token and re.fullmatch(TWITCH_LOGIN_RE, login or ""):
        # only when the streamer ticked the Twitch card's box, and only while connected
        out.append(event("twitch_channel", at=now, login=login))
    return out


def _feature_uses(cfg) -> dict[str, int]:
    """How many times each feature in cfg.stats_used was used since the last send. One an
    older version noted, with no number, counts once."""
    counts = cfg.stats_use_counts if isinstance(cfg.stats_use_counts, dict) else {}
    have = cfg.stats_used if isinstance(cfg.stats_used, list) else []
    out = {}
    for k in have:
        n = counts.get(k)
        out[k] = n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 1
    return out


# how long the app was open: added up every OPEN_TICK_S (open_tick); a longer gap than
# OPEN_GAP_S (the PC slept or hibernated) counts as nothing
OPEN_TICK_S = 300
OPEN_GAP_S = 600
_open_mark: float | None = None


def open_tick(cfg, now: float | None = None) -> None:
    """Add the time since the last tick to cfg.stats_open_s (for the next daily count's
    `open/`). Called at start, every OPEN_TICK_S, before a send and at quit."""
    global _open_mark
    now = time.monotonic() if now is None else now
    counting = enabled() and allowed()   # off: nothing piles up for later
    if counting and _open_mark is not None and 0 < now - _open_mark <= OPEN_GAP_S:
        cfg.stats_open_s = max(0.0, float(cfg.stats_open_s or 0)) + (now - _open_mark)
    if counting:   # things done per day, for *Enjoying Onion Board?* (not open time)
        enjoy.add(cfg, total_plays(cfg), sum(_use_counts.values()))
    _open_mark = now


def downloaded(cfg, url: str, via: str, kind: str, ok: bool, why: str = "",
               took_s: float | None = None) -> None:
    """A link or web-search pick finished (features/sounds/linkbar.py): `via` "link" or "search",
    `kind` "add" or "play", `why` it failed (DL_FAILS), `took_s` how long from the click.
    Counted as used() names, one more for the next daily `downloads/` when it worked (only
    while the count is on, like open_tick), and its time (timed)."""
    site = download_site(url)
    achievements.downloaded(site, ok, kind)
    if took_s is not None:
        timed("download", took_s, site=site, via=via if via in ("link", "search") else "",
              ok="yes" if ok else (why if why in DL_FAILS else "other"))
    if not ok:
        used(f"dl-failed-{site}")
        used(f"dl-failed-why-{why if why in DL_FAILS else 'other'}")
        return
    for k in (site, via, kind):
        used(f"dl-{k}")
    if enabled() and allowed():
        cfg.stats_downloads = max(0, int(cfg.stats_downloads or 0)) + 1


def started(cfg) -> None:
    """At start: count this launch for the next daily count's `launches/`, and when
    another version ran here last, keep `updated/<from>-to-<to>` for the next send
    (however it was updated: *Update now*, the installer, a download). Nothing piles
    up while the count is off; the version is noted either way. What that version left
    waiting is marked as its own first (usageevents.after_update)."""
    old, cfg.stats_version = cfg.stats_version, __version__
    if old != __version__ and isinstance(cfg.stats_events, list):
        cfg.stats_events = usageevents.after_update(
            [e for e in cfg.stats_events if isinstance(e, dict)],
            old if re.fullmatch(VERSION_RE, old or "") else "")
    if not enabled() or not allowed():
        return
    cfg.stats_launches = max(0, int(cfg.stats_launches or 0)) + 1
    if old and old != __version__ and re.fullmatch(VERSION_RE, old):
        _keep(cfg, [event("updated", **{"from": old})])


def total_plays(cfg) -> int:
    return sum(max(0, int(getattr(m, "plays", 0) or 0)) for m in cfg.sounds)


def settle(cfg, now: float) -> None:
    """Once: when this install started, for age/. A copy counted before this existed
    (or with sounds already played) isn't a new install: its age comes from the app
    folder, and its first steps are long done, so they're never sent."""
    if cfg.stats_started:
        return
    if cfg.stats_sent or total_plays(cfg):
        born = cfg.stats_sent or now
        try:
            from soundboard.sounds.library import APP_DIR
            born = min(born, APP_DIR.stat().st_ctime)   # created, on Windows
        except (OSError, ImportError):
            pass
        cfg.stats_started = born
        cfg.stats_steps = list(STEPS)
        cfg.stats_plays = total_plays(cfg)
    else:
        cfg.stats_started = now


_used: set[str] = set()   # features used this run, kept in cfg by remember()
_use_counts: dict[str, int] = {}   # how many times each, this run


def addon_tag(module_id: str) -> str:
    """An add-on's id as a count's word: one of ADDONS, else "other"."""
    return module_id if module_id in ADDONS else "other"


def used(key: str) -> None:
    """Feature `key` (one of FEATURES) was used, for the next daily count (and for
    Settings > Achievements' counting)."""
    achievements.event(key)
    if key in FEATURES and allowed():   # off: nothing piles up for later
        _used.add(key)
        _use_counts[key] = _use_counts.get(key, 0) + 1


_once: set[str] = set()      # used_once(): counted already this run
_showing: set[str] = set()   # shown(): showing now, counted when it came


def used_once(key: str) -> None:
    """`key` was used, counted once a run: for something that's asked many times a minute
    by a program (the control API, a Stream Deck asking for its keys' pictures)."""
    if key not in _once:
        _once.add(key)
        used(key)


def shown(key: str, on: bool = True) -> None:
    """Something the app shows (a warning, a ring) is showing now (`on`) or not. Called
    on every refresh: counted once each time it comes up, never once per refresh."""
    if not on:
        _showing.discard(key)
    elif key not in _showing:
        _showing.add(key)
        used(key)


def voice_slug(name: str) -> str:
    """A voice changer voice's name as a count's word ("Slowed + reverb" -> slowed-reverb)."""
    return re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")


_voice_on: dict[str, str] = {}   # kind -> the voice counted as on now
_voice_picked: dict[str, str] = {}   # kind -> the voice picked now, by its own name


def voice_used(kind: str, voice: str, on: bool = True) -> None:
    """`voice` was switched on, or picked while on (`kind`: "voice" the voice changer, where
    `voice` is its preset's name, or "ai-voice", where it's the voice's id): counted as
    `used/<kind>-used-<name>` for one of the app's own voices, and as `-used-own` for any
    other (one someone made or imported: never its name). Once per switch-on or
    pick, however often the settings behind it change; `on` False forgets it."""
    if kind == "voice":
        word = voice_slug(voice)
        word = word if word in VOICES else OWN_VOICE
    elif kind == "ai-voice":
        word = voice if voice in AI_VOICES else OWN_VOICE
    else:
        return
    if not on:
        _voice_on.pop(kind, None)
        _voice_picked.pop(kind, None)
        return
    if kind == "voice" and _voice_picked.get(kind) != voice:
        # the voice changer counts as used once per switch-on or voice picked, not once
        # per settings change (a slider drag sends dozens)
        _voice_picked[kind] = voice
        used("voice-changer")
    if _voice_on.get(kind) != word:
        _voice_on[kind] = word
        used(f"{kind}-used-{word}")


def ffmpeg_state(cfg, state: str, fault: str = "", whose: str = "") -> None:
    """Remember a broken copy or failed get until a later check verifies it works.
    The marker survives daily sends and restarts; missing on a new install is normal,
    and an unknown check or a cancelled get cannot prove recovery. A check that only
    timed out ("slow") is neither: on a new install's first start the virus scan of the
    new ffmpeg.exe can outlast it, and it works a moment later. If the get it starts
    then fails, get-failed still counts. Only fixed feature
    names are counted, never a path or error message; a broken one also with `fault`
    (ffmpegget.Health.fault: `gone`, `err-193`, `exit-N`) and `whose` copy it is
    (`scoop`, `python`...) by failed().
    On purpose, only this count's own switch (and Offline / Tor) stop it, not FFmpeg's
    download switch: the check that finds a broken copy is local, so with that switch off
    a broken copy still counts, no get runs (so no get-failed), and a copy the user fixes
    themselves still counts as recovered on the next check.
    """
    if not enabled() or not allowed() or net.mode() == net.TOR:
        cfg.stats_ffmpeg_failed = False
        return
    if state == "slow":
        return
    if state in ("broken", "get-failed"):
        cfg.stats_ffmpeg_failed = True
        if state == "broken":
            used("ffmpeg-broken")
            failed("ffmpeg-broken", fault, whose)
    elif state == "ok" and cfg.stats_ffmpeg_failed:
        used("ffmpeg-recovered")
        cfg.stats_ffmpeg_failed = False


def remember(cfg) -> None:
    """Keep this run's used() features in cfg (so they survive a quit before the
    next daily count). With the count off, nothing is kept: what waited is dropped, so
    switching it back on never sends what happened while it was off. Also notes Lite mode
    and where sounds go for a problem's `ctx` (usageevents.set_context)."""
    set_context(lite=bool(getattr(cfg, "lite_mode", False)),
                route=cfg.route if getattr(cfg, "route", "") in ROUTES else "")
    if _off(cfg):
        _used.clear()
        _use_counts.clear()
        del _pending[:]
        _ones.clear()
        cfg.stats_used, cfg.stats_pending, cfg.stats_tabs = [], [], []
        cfg.stats_events, cfg.stats_use_counts, cfg.stats_unsent = [], {}, []
        cfg.stats_on_said = []
        cfg.stats_problems_seen = max(cfg.stats_problems_seen or 0, time.time())
        return
    _keep_ones(cfg)
    have = cfg.stats_used if isinstance(cfg.stats_used, list) else []
    new = [k for k in FEATURES if k in _used and k not in have]
    _used.clear()
    if new:
        cfg.stats_used = [*have, *new]
    counts = dict(cfg.stats_use_counts) if isinstance(cfg.stats_use_counts, dict) else {}
    for k, n in list(_use_counts.items()):
        if k in FEATURES:
            counts[k] = min(max(0, int(counts.get(k) or 0)) + n, usageevents.MAX_COUNT)
    _use_counts.clear()
    cfg.stats_use_counts = counts
    if isinstance(cfg.stats_pending, list) and cfg.stats_pending:   # left by an older version
        _keep(cfg, [older(e) for e in cfg.stats_pending if isinstance(e, str)])
        cfg.stats_pending = []
    if _pending:   # note()d events: kept in cfg too, so a quit before the send keeps them
        taken = _pending[:]
        del _pending[:len(taken)]
        _keep(cfg, taken)
    elif not isinstance(cfg.stats_events, list):
        cfg.stats_events = []


def features_now(cfg) -> list[str]:
    """Features that are set up, counted as used every day they are."""
    out = []
    if any(getattr(m, "hotkey", "") for m in cfg.sounds) or cfg.category_hotkeys:
        out.append("hotkeys")
    if cfg.remote_addons or cfg.api_enabled:
        out.append("phone-remote")
    stream = cfg.api_stream if cfg.api_enabled and isinstance(cfg.api_stream, dict) else {}
    if stream.get("chat"):
        out.append("api-chat-rules")
    if stream.get("alerts") and stream.get("alerts_on", True) is not False:
        out.append("api-alerts")
    if cfg.hidden_from_all:
        out.append("hidden-from-all")
    fx = cfg.voice_fx if isinstance(cfg.voice_fx, dict) else {}
    bg = (fx.get("effects") or {}).get("backdrop") if fx.get("enabled") else None
    if isinstance(bg, dict) and bg.get("on"):
        from engine.dsp.voicefx import backdrop
        if bg.get("sounds") or any(_positive(bg.get(k)) for k in backdrop.LAYERS):
            out.append("voice-background")
        if bg.get("sounds"):
            out.append("voice-background-sounds")
    if cfg.also_send:
        out.append("also-send")
    if not cfg.theme_texture:
        out.append("textures-off")
    from soundboard.online.network import quality
    if not quality.current.keep_source:
        out.append("source-off")
    if set(cfg.apps_categories or ()) - set(APPS_BUILT_IN):
        out.append("apps-own-categories")
    if not cfg.sidebar_open:
        out.append("rail-shut")
    if cfg.net_mode in ("proxy", "tor"):
        out.append(f"net-{cfg.net_mode}")
    if cfg.net_offline:
        out.append("net-offline")
    if cfg.playing_background:
        out.append("playing-bg")
    modes = {getattr(m, "mode", "") for m in cfg.sounds}
    out += [f"press-{k}" for k in PRESS_MODES if k in modes]
    for key, view in (("sounds", cfg.pad_view), ("apps", cfg.app_view)):
        if view == "list":
            out.append(f"view-list-{key}")
    if not cfg.hotkeys_share:
        out.append("hotkeys-share-off")
    if cfg.voice_hotkeys:
        out.append("voice-hotkeys")
    if not cfg.voice_level:
        out.append("voice-leveler-off")
    voices = [(getattr(m, "fx", None) or {}).get("voice") for m in cfg.sounds]
    voices = [v for v in voices if isinstance(v, dict) and v]
    if voices:
        out.append("sound-voice")
    if any(v.get("ai") for v in voices):
        out.append("sound-ai-voice")
    if cfg.lite_mode:
        out.append("lite-mode")
    from engine.mic import processor
    if processor.native() == "arm64":
        out.append("arm-pc")
    if cfg.light_voice in ("on", "off"):   # picked by hand ("auto" follows Lite mode)
        out.append(f"light-voice-{cfg.light_voice}")
    if cfg.twitch_token:
        out.append("twitch-connected")
    if cfg.achievement_popups:
        out.append("achievement-popups")
        if cfg.achievement_sound:
            out.append("achievement-chime")
    from engine.mic import michelper
    if cfg.route == "mic" and michelper.known():   # its last check's answer, no new one
        out.append("mic-helper")
    if not cfg.mic_helper:
        out.append("mic-helper-off")
    if cfg.autoplays:
        out.append("autoplay-configured")
    if "upnext" not in cfg.tabs_off:   # (it starts off)
        out.append("upnext-tab-on")
    if cfg.ram_release_interval:
        out.append("resource-auto-release")
    if cfg.save_edits_on_disk and cfg.save_edits_over_original:
        out.append("save-edits-over-original")
    if cfg.overlap_sounds:
        out.append("overlap-sounds")
    if cfg.song_fade > 0:
        out.append("song-fade-on")
    if cfg.press_again_stops:
        out.append("press-again-stops")
    if cfg.category_programs and cfg.category_programs_on:
        out.append("category-auto-switch")
    if cfg.replay_hotkey:
        out.append("instant-replay")
    if cfg.show_hotkey:
        out.append("open-app-hotkey-set")
    if _has_hotkeys_on(cfg, _is_midi):
        out.append("midi-hotkeys")
    if _has_hotkeys_on(cfg, _is_pad):
        out.append("gamepad-hotkeys")
    out += _overlay_now(cfg.overlay)
    if cfg.scoped_hotkeys:
        out.append("scoped-hotkeys")
    if cfg.number_keys:
        out.append("number-keys")
        if cfg.number_keys == "custom":
            out.append("number-keys-custom")
        elif cfg.number_keys != "alt":
            out.append("number-keys-other-hold")
        if cfg.number_list:
            out.append("number-list")
        if not cfg.number_hotkeys_first:
            out.append("number-digits-first")
    if cfg.eq_enabled:
        out.append("eq-on")
    if cfg.duck_db < 0:
        out.append("ducking-on")
    if cfg.mic_gate:
        out.append("mic-gate")
    return out


def _is_midi(combo: str) -> bool:
    from soundboard.control.hotkeys import midi
    return midi.is_midi(combo)


def _is_pad(combo: str) -> bool:
    from soundboard.control.hotkeys import pads
    return pads.is_pad(combo)


def _overlay_now(raw) -> list[str]:
    """How the in-game overlay is set up (OverlaySettings.to_dict()), as names only."""
    if not isinstance(raw, dict):
        return []
    views = raw.get("views")
    views = views if isinstance(views, list) else []
    layouts = [raw, *(v for v in views if isinstance(v, dict))]
    out = [k for k, on in (("overlay-has-presets", raw.get("presets")),
                           ("overlay-has-views", views),
                           ("overlay-has-layout", any(v.get("layout") for v in layouts)),
                           ("overlay-has-window", any(
                               isinstance(d, dict) and d.get("id") == "window"
                               for v in layouts for d in v.get("layout") or ())),
                           ("overlay-hold", raw.get("mode") == "hold")) if on]
    out += _overlay_changed(raw)
    return [*out, "overlay-customised"] if out else []


def _overlay_changed(raw: dict) -> list[str]:
    """Which of the overlay's settings aren't the default, in any of its views (a preset
    can have its own size, background and colours): names only, never what they're set to."""
    from soundboard.features.sounds.overlays.overlaysettings import COLOURS, OverlaySettings
    usual = OverlaySettings()
    try:
        s = OverlaySettings.from_dict(raw)
    except Exception as e:  # noqa: BLE001  (damaged settings never stop the count)
        log.info("overlay settings not counted: %s", type(e).__name__)
        return []
    looks = [vars(s), *(vars(v) for v in s.views)]

    def differs(key: str, *where: dict) -> bool:
        default = getattr(usual, key)
        return any(d.get(key, default) != default for d in where)

    return [k for k, on in (
        ("overlay-colours", any(differs(c, vars(s), *s.presets) for c in COLOURS)),
        ("overlay-position", differs("position", *looks)),
        ("overlay-monitor", differs("monitor", *looks)),
        ("overlay-size", differs("scale", *looks, *s.presets)),
        ("overlay-opacity", differs("opacity", *looks, *s.presets)),
        ("overlay-hidden-parts", differs("hidden", *looks)),
        ("overlay-keys", differs("keys", vars(s))),
        ("overlay-stays-open", differs("close_after_play", vars(s))),
        ("overlay-autohide", differs("autohide", vars(s)))) if on]


def _has_hotkeys_on(cfg, on_it) -> bool:
    """Is a hotkey on a MIDI controller or a gamepad (`on_it` says of a key)?"""
    if any(on_it(getattr(m, "hotkey", "") or "") for m in cfg.sounds):
        return True
    for mapping in (cfg.category_hotkeys, cfg.voice_hotkeys, cfg.tab_keys):
        if isinstance(mapping, dict) and any(on_it(k or "") for k in mapping.values()):
            return True
    for attr in ("stop_hotkey", "stop_sounds_hotkey", "pause_hotkey", "skip_hotkey",
                 "overlay_hotkey", "overlay_pad_hotkey",
                 "random_hotkey", "last_hotkey", "next_cat_hotkey", "prev_cat_hotkey",
                 "vol_up_hotkey", "vol_down_hotkey", "mic_hotkey", "clean_hotkey",
                 "voice_hotkey",
                 "voices_hotkey", "voice_hold_hotkey", "voice_random_hotkey",
                 "say_clip_hotkey", "say_box_hotkey", "hotkeys_off_hotkey", "replay_hotkey",
                 "number_hotkey", "show_hotkey"):
        if on_it(getattr(cfg, attr, "") or ""):
            return True
    return False


def _positive(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0


def achieved(ach_id: str) -> None:
    """An achievement was earned (core/community/achievements.py): its id, for the next daily count.
    Ids not in its fixed list (a newer version's) are never sent."""
    if ach_id in achievements.BY_ID:
        used(ach_tag(ach_id))


def live_preset_tag(name: str) -> str:
    """A Live controls effect preset's name as a count's word ("Bass boosted" ->
    bass-boosted); one not in LIVE_PRESETS is "other"."""
    tag = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return tag if tag in LIVE_PRESETS else "other"


def game_tag(name: str) -> str:
    """A Bun game's name as a count's word: one of BUN_GAMES, else "other"."""
    return name if name in BUN_GAMES else "other"


def pack_tag(pack_id: str) -> str:
    """A free pack's id as a count's word: one of PACKS, else "other" (a pack from
    the online list that's newer than this version)."""
    return pack_id if pack_id in PACKS else "other"


def about(cfg, now: float) -> tuple[dict, list[str]]:
    """The daily event's picture of how it's used (see the docstring): buckets and names
    from fixed lists only. And the features that are set up today."""
    got = cfg.achievements.get("got") if isinstance(cfg.achievements, dict) else None
    got = got if isinstance(got, dict) else {}
    score = sum(achievements.points(a) for a in achievements.ALL if a.id in got)
    attrs = {"age": age_bucket((now - (cfg.stats_started or now)) / DAY_S),
             "route": cfg.route if cfg.route in ROUTES else "",
             "sounds": bucket(len(cfg.sounds)),
             "played": bucket(total_plays(cfg) - cfg.stats_plays),
             "open": open_bucket(cfg.stats_open_s or 0),
             "downloads": download_bucket(cfg.stats_downloads or 0),
             **lang_attrs(cfg),
             "theme": theme_tag(cfg.theme),
             "launches": launch_bucket(cfg.stats_launches or 0),
             "achievements": ach_bucket(len(got)),
             "ach_score": score_bucket(score)}
    return attrs, features_now(cfg)


def lang_attrs(cfg) -> dict:
    """The language the app is showing and where it came from (`lang`: `de`, `lang_source`:
    picked in Settings, `default` when none is picked so English, or `windows` once the
    board follows Windows by itself). And Windows' own display language as a catalog the
    app ships (`lang_windows`; `en` when none fits), to see which languages people would
    like. Language codes only, never the locale."""
    def code(c: str) -> str:
        return c if re.fullmatch(LANG_RE, c or "") else "other"
    if cfg.language:
        source = "picked"
    else:
        source = "windows" if i18n.FOLLOW_WINDOWS else "default"
    return {"lang": code(i18n.current()), "lang_source": source,
            "lang_windows": code(i18n.resolve(i18n.windows_language()))}


def tab_opened(cfg, key: str) -> None:
    """Remember that tab `key` was opened, for the next daily count, and that it's the one
    on screen, for a problem's `ctx`."""
    if key in TABS:
        set_context(screen=key)
    tabs = cfg.stats_tabs if isinstance(cfg.stats_tabs, list) else []
    if key in TABS and key not in tabs and not _off(cfg):
        cfg.stats_tabs = [*tabs, key]


TIMED = ("download", "mic-setup", "device-gone")   # what timed() measures
MAX_TIMED = 40   # different (what, words) per send: past it, more of the same only
_timed: dict[tuple, list[float]] = {}   # (what, words) -> [n, total s, longest s, shortest s]


def timed(what: str, seconds: float, **words: str) -> None:
    """`what` (one of TIMED) took `seconds`: summed in memory as how many, the average,
    the longest and the shortest, sent as one `timing` event per kind with the next count
    (timings). `words` tell kinds apart: fixed words only (a site's name from DL_SITES,
    `yes`, a DL_FAILS reason), never a link or a name. Any thread."""
    if what not in TIMED or not isinstance(seconds, (int, float)) or not 0 <= seconds < 86400:
        return
    if not enabled() or not allowed():   # off: nothing piles up for later
        return
    key = (what, tuple(sorted((k, v) for k, v in words.items() if v)))
    have = _timed.get(key)
    if have is None:
        if len(_timed) >= MAX_TIMED:
            return
        _timed[key] = [1, seconds, seconds, seconds]
    else:
        have[0] += 1
        have[1] += seconds
        have[2] = max(have[2], seconds)
        have[3] = min(have[3], seconds)


def timings() -> list[dict]:
    """timed()'s sums as events, starting again from none (usagelog.flush)."""
    out = []
    for key in list(_timed):
        got = _timed.pop(key, None)
        if got is None:
            continue
        n, total, longest, shortest = got
        what, words = key
        out.append(event(TIMING, what=what, n=int(n), avg_s=round(total / n, 2),
                         max_s=round(longest, 2), min_s=round(shortest, 2), **dict(words)))
    return out


def ready(shown: bool, updating: bool = False, **phases: float) -> None:
    """The start finished: the window is up (`shown`), or only the tray icon. A `run.ready`
    with how long it took from the process's start (`startup_s`). `updating`: it didn't
    open, it downloaded and started the installer of a newer version instead (a
    download's time, not a start's). `phases`: how many seconds parts of the start took
    (`window_s`, `devices_s`, ...: app.py's names, numbers only)."""
    parts = {k: round(max(float(v), 0.0), 1) for k, v in phases.items()
             if k.endswith("_s") and isinstance(v, (int, float)) and v > 0.0}
    one = event(RUN_READY, startup_s=round(max(usageevents.since_start(), 0.0), 1),
                tray=not shown and not updating, update=updating)
    if parts:
        one.setdefault("attrs", {}).update(parts)
    note(one)


_addons: list[str] = []


def addon_loaded(module_id: str) -> None:
    """An add-on was loaded into the app: its tag goes in a problem's `ctx` from now on."""
    tag = addon_tag(module_id)
    if tag not in _addons:
        _addons.append(tag)
        set_context(addons=_addons)


_pending: list[dict] = []   # events for the next send, such as an unclean exit found at start
MAX_PENDING = 50            # one-off events kept in cfg.stats_events while unsent


def note(one: dict | None) -> None:
    """Send event `one` with the next count (any thread: remember() moves it into cfg)."""
    if one and allowed():   # off: nothing piles up for later
        _pending.append(one)


def _keep(cfg, events) -> None:
    """Keep one-off events in cfg.stats_events until a send takes them."""
    have = [e for e in (cfg.stats_events if isinstance(cfg.stats_events, list) else [])
            if isinstance(e, dict)]
    cfg.stats_events = usageevents.worst_first(
        merged([*have, *(usageevents.kept(e) for e in events if e)]), MAX_PENDING)[:MAX_PENDING]


_warned: set[str] = set()   # reportable problems handled this run, for warned()


def warned(e: BaseException) -> None:
    """The app caught an error it couldn't fix and showed the user itself, as a warning
    instead of a crash (errors.warn / errors.html): count that it happened, once per
    distinct (type, place) per run, as a `warned` event with the type and the chain of our
    own code it came from (like `error` events), its whole stack, thread and the exceptions
    that led to it (usagetrace.exc_trace), never its message (a message can hold a path, a
    device or a user name). A string problem (no traceback) isn't counted."""
    if not isinstance(e, BaseException):
        return
    frames = _tb_frames(e.__traceback__)
    _warned_event(type(e).__name__, frames[-1].rsplit(":", 1)[0] if frames else "", frames,
                  exc_trace(e, thread_tag(threading.current_thread().name)))


def warned_at(kind: str, where: str = "") -> None:
    """warned() for an error caught in another process (the mic effect's admin step,
    read back from its log): its type `kind` (`struct.error`) and `where`, the deepest
    of our own lines (`engine/mic/micadmin.py:445`), or "" if none. Anything else
    isn't counted."""
    if not re.fullmatch(r"[A-Za-z_][\w.]{0,60}", kind or ""):
        return
    if where and not re.fullmatch(_OUR_FILE.pattern + r":\d{1,6}", where):
        where = ""
    _warned_event(kind, where, [f"{where}:"] if where else [])


def _warned_event(kind: str, where: str, frames: list[str], trace: dict | None = None) -> None:
    key = f"{kind}@{where}" if where else kind
    if key in _warned:
        return
    _warned.add(key)
    note(event("warned", version=__version__, type=kind, **place(frames), **(trace or {})))


# the counts that only said "another reason" or "timed out", given a detail by failed()
FAILED = ("dl-other", "search-other", "search-timeout", "ffmpeg-broken", "ffmpeg-get",
          "ffmpeg-passed", "mic-code-1", "mic-code", "addon-other", "addon-step",
          "audio-dll", "helper", "speech-start", "voice-describe", "voice-import",
          "custom-voice", "pack",
          "radio-station", "radio-list", "file-window", "midi-open")
# one part of a failed() detail: a word or number we made (`helper`, `http-403`,
# `err-10013`), or an error's type with the deepest of our own lines
# (`OSError@soundboard/addons/modules.py:771`); never a message, a path or a link
_DETAIL = re.compile(r"[A-Za-z_][\w.-]{0,60}(?:@" + _OUR_FILE.pattern + r":\d{1,6})?")
_failed: set[str] = set()   # failed() details sent this run


def failed(what: str, *detail: str) -> None:
    """Count `what` (one of FAILED), a count that only says it failed, with what was known
    where it did: a `failed` event whose `detail` is a list of words or numbers we made or
    an error's type and place (error_detail, timeout_kind), and those as fields of their own
    when they have one (_detail_fields). Never its message. Once per distinct one per run;
    a part that isn't one of those is left out."""
    parts = [d for d in detail if d and _DETAIL.fullmatch(d)][:4]
    if what not in FAILED or not parts:
        return
    key = "/".join((what, *parts))
    if key in _failed:
        return
    _failed.add(key)
    note(event("failed", version=__version__, what=what, detail=parts,
               **_detail_fields(parts)))


def audio_dlls() -> None:
    """Count each of the app's own audio DLLs that didn't load this start, and why."""
    from engine.dsp import nativedsp
    from engine.playback import nativeengine
    for dll, why in (("obdsp", nativedsp.FAULT), ("obengine", nativeengine.FAULT)):
        if why:
            failed("audio-dll", dll, why)


def _detail_fields(parts: list[str]) -> dict:
    """failed()'s words as fields: `OSError@soundboard/x.py:12` as type, file and line,
    `http-404` as http, `err-5` as win_error, `errno-13` as errno, `site-youtube` (a
    download's site, DL_SITES) as site, `ytdlp-…` (where in yt-dlp, error_detail) as ytdlp."""
    out: dict = {}
    for p in parts:
        kind, at, where = p.partition("@")
        if at:
            file, _, line = where.rpartition(":")
            out.update(type=kind, file=file, line=int(line))
        elif m := re.fullmatch(r"(http|err|errno)-(\d{1,10})", p):
            key = {"http": "http", "err": "win_error", "errno": "errno"}[m.group(1)]
            out[key] = int(m.group(2))
        elif (site := p.removeprefix("site-")) != p and site in DL_SITES:
            out["site"] = site
        elif p.startswith("ytdlp-"):
            out["ytdlp"] = p.removeprefix("ytdlp-")
    return out


def error_detail(e: BaseException | None) -> list[str]:
    """What failed() may say about exception `e`: its type (yt-dlp's own class for a
    download error, `.kind`), where in our code it was raised when that's known, where in
    yt-dlp it broke (`.place`, ytworker.yt_place), and the number it carried:
    a web status (`http-404`), a Windows error (`err-5`) or an errno
    (`errno-13`), read from the exception or its text. Nothing else of the text."""
    if e is None:
        return []
    kind = getattr(e, "kind", "") or type(e).__name__
    where = _tb_where(e.__traceback__)
    out = [f"{kind}@{where}" if where else kind]
    if place := getattr(e, "place", ""):
        out.append(str(place))
    text = f"{getattr(e, 'raw', '')} {e}"
    code = getattr(e, "code", None)
    m = re.search(r"HTTP Error (\d{3})", text)
    if isinstance(code, int) and 100 <= code <= 599:
        out.append(f"http-{code}")
    elif m:
        out.append(f"http-{m.group(1)}")
    win = getattr(e, "winerror", None)
    num = getattr(e, "errno", None)
    m = re.search(r"\[WinError (\d{1,10})\]", text)
    m2 = re.search(r"\[Errno (\d{1,5})\]", text)
    if isinstance(win, int):
        out.append(f"err-{win & 0xFFFFFFFF}")   # (some come as negative numbers)
    elif m:
        out.append(f"err-{m.group(1)}")
    elif isinstance(num, int):
        out.append(f"errno-{num}")
    elif m2:
        out.append(f"errno-{m2.group(1)}")
    return out


def failure_detail(why: str, e: BaseException | None) -> list[str]:
    """What failed() may add to a download or search that failed with DL_FAILS `why`:
    for "other" the error (error_detail), for "timeout" which wait ran out
    (timeout_kind); nothing for the others, their word says it."""
    if why == "other":
        return error_detail(e)
    return [timeout_kind(e)] if why == "timeout" else []


def timeout_kind(e: BaseException | str | None) -> str:
    """Which wait ran out, from a timed-out download's text: our own wait for the download
    helper (`helper`), the connection being made (`connect`), the secure handshake
    (`handshake`), an answer that stopped coming (`read`), else `other`."""
    if getattr(e, "kind", "") == "helper-timeout":
        return "helper"
    text = f"{getattr(e, 'raw', '')} {e}".lower()
    return ("handshake" if "handshake" in text else
            "connect" if re.search(r"connect(?:ion)?\b[^.]{0,80}timed? ?out|connect timeout",
                                   text) else
            "read" if re.search(r"read timed? ?out|read operation timed out", text) else
            "other")


def uninstall_event() -> dict:
    return event("uninstall")


OPT_OUT_WHERE = ("installer", "settings")
OPT_OUT_TIMEOUT_S = 5   # the installer waits on it: never long


def opt_out(where: str) -> bool:
    """Count me in switched from on to off (`where`: the installer's box or Settings):
    one last `opt_out` event so we know how many people aren't counted, then nothing
    ever again. No random ID, no tag: it can't be tied to anything they
    sent before. Only while the count is still allowed (call it before switching it
    off), and never in Tor mode (SECURITY.md). Waits for the answer: call it off the
    UI thread."""
    if (where not in OPT_OUT_WHERE or not enabled() or not net.allowed(FEATURE)
            or net.mode() == net.TOR):
        return False
    _ones.clear()   # one that didn't arrive isn't kept: this is the last
    netlog.cause(FEATURE, f"Anonymous usage count (opt-out {where}, the last one)")
    return send([event("opt_out", where=where)], timeout=OPT_OUT_TIMEOUT_S)


INSTALLED_TIMEOUT_S = 5   # the installer waits on it: never long


def installed(cfg) -> bool:
    """The installer's last step on a new install with Count me in ticked (`--usage-count
    on`): one `installed` event with this PC's tag, the same one its first start sends, so
    a download that was installed but never started can be told from one never installed.
    Only for a copy never counted before (an update or a reinstall over an old config
    sends nothing) and only once; never in Tor mode. Waits for the answer. One that didn't
    arrive goes with the first start's count. Call it after the count's switch is set, and
    save cfg after: it makes the ID."""
    if (cfg.stats_sent or cfg.stats_first_sent or cfg.stats_installed or not enabled()
            or _off(cfg) or net.mode() == net.TOR):
        return False
    install_id(cfg)
    cfg.stats_installed = time.time()
    netlog.cause(FEATURE, "Anonymous usage count (installed)")
    one = _Sending(None, _messages([event("installed")], **_tagged(cfg)), INSTALLED_TIMEOUT_S)
    one.run()
    _ones.append(one)
    _keep_ones(cfg)
    return bool(one.taken)


def update_event(to: str) -> dict:
    """The event for *Update now* from this version to `to`."""
    return event("update_now", to=to)


MAX_EVENTS = 100   # the server's most per request: a longer list goes in parts
MAX_BODY = 96 * 1024   # bytes per request, under the server's 128 KB (whole stacks are long)


def parts(events: list[dict]) -> list[list[dict]]:
    """`events` as requests: MAX_EVENTS at most and about MAX_BODY bytes at most each (an
    event is never split). One empty part for none."""
    out: list[list[dict]] = [[]]
    size = 0
    for e in events:
        one = len(json.dumps(e)) + 2
        if out[-1] and (len(out[-1]) >= MAX_EVENTS or size + one > MAX_BODY):
            out.append([])
            size = 0
        out[-1].append(e)
        size += one
    return out


def _messages(events: list[dict], install: str = "", run: str = "") -> list[dict]:
    """`events` as whole requests (parts, usageevents.message)."""
    return [usageevents.message(part, install, run) for part in parts(events)]


def send(events: list[dict], timeout: float = TIMEOUT_S, install: str = "", run: str = "") -> bool:
    """POST them to the counter in parts (parts). True if it took them all (it stops at
    the first part it didn't take). Call off the UI thread."""
    return all(_post(m, timeout) for m in _messages(events, install, run))


REFUSED = ""   # _post's answer for a "no" that asking again won't change (falsy, like False)


def _post(message: dict, timeout: float) -> bool | str | None:
    """One request. True: the counter took it. False: it didn't. REFUSED: nor would it the
    next time. None: nobody knows, as it may have arrived with only the answer late or
    lost."""
    req = urllib.request.Request(ENDPOINT, data=json.dumps(message).encode("utf-8"),
                                 method="POST", headers={"Content-Type": "application/json",
                                                         "User-Agent": "OnionBoard"})
    try:
        with net.urlopen(req, timeout=timeout, feature=FEATURE) as r:
            return 200 <= r.status < 300
    except urllib.error.HTTPError as e:
        log.info("usage count not sent: %s", e)
        if e.code == 503 and not message.get("run"):   # "try later": see _Sending._all
            return False
        # only these two are about the message itself; any other may be over next time
        return None if e.code >= 500 else REFUSED if e.code in (400, 413) else False
    except (urllib.error.URLError, net.ProxyError) as e:   # never connected, or switched off
        log.info("usage count not sent: %s", e)
        return False
    except Exception as e:  # noqa: BLE001 - sent, then no answer
        log.info("usage count not answered: %s", e)
        return None


MAX_UNSENT = 6   # messages waiting in cfg.stats_unsent, from which no more are added


def _unsent(cfg) -> list[dict]:
    """The whole messages in cfg.stats_unsent: the counter may have them already, so they
    only ever go again exactly as they were. Rebuilt with newer counts they'd be a second
    report of the same things."""
    have = cfg.stats_unsent if isinstance(cfg.stats_unsent, list) else []
    return [m for m in have if isinstance(m, dict) and isinstance(m.get("events"), list)]


_switched_off = 0   # how often Count me in went off since the app started
_unticked = False   # it's off, but net hasn't heard yet: the opt-out is on its way


def switched_off() -> None:
    """Count me in was just unticked: a send on its way stops before its next message, for
    good (ticked again meanwhile too), and nothing new starts (allowed). net only hears of
    it once the opt-out has gone, so it can't stop them itself: net_told() then. Call it on
    the thread that owns cfg."""
    global _switched_off, _unticked
    _switched_off += 1
    _unticked = True
    _ones.clear()


def net_told() -> None:
    """net knows the switch as it is now, off or on again: it's the one to ask from here."""
    global _unticked
    _unticked = False


def times_off() -> int:
    """How often Count me in went off since the app started: another number than when
    something began means it's dropped, also when it's ticked again by now."""
    return _switched_off


class _Sending:
    """Messages on their way, on a thread of their own: `waiting` (from cfg.stats_unsent)
    first, then the new ones `build()` makes there. The thread never touches cfg: settle()
    does, on the thread that owns it."""

    def __init__(self, cfg, waiting: list[dict], timeout: float, build=None, clear=None,
                 on_done=None):
        self.cfg, self.waiting, self.timeout = cfg, waiting, timeout
        self.build, self.clear = build, clear   # clear(): take what build() took out of cfg
        self.on_done = on_done
        self.began = _switched_off
        self.new: list[dict] = []
        self.taken: list[dict] = []    # the counter said yes
        self.unsure = False            # the last one may have arrived
        self.refused: list[dict] = []  # never wanted: dropped, so they don't hold up the rest
        self.done = self.settled = self.cleared = False
        self.lock = Lock()   # between build()'s answer and settle()
        self.thread = threading.Thread(target=self.run, daemon=True, name="usage-count")

    def start(self) -> None:
        self.thread.start()

    def run(self) -> None:
        try:
            if self._all(self.waiting) and self.build:
                new = self.build()
                with self.lock:
                    if self.settled:   # the app is closing: what's new goes with that report
                        return
                    self.new = new
                self._all(new)
        finally:
            self.done = True
        if self.on_done and (self.taken or self.refused or self.unsure):
            self.on_done(self.settle)

    def _dropped(self) -> bool:
        """Count me in went off since this began: nothing more of it goes, now or later."""
        return self.began != _switched_off

    def _all(self, messages: list[dict]) -> bool:
        for m in messages:
            if self._dropped() or not allowed():
                return False
            # without a run ID (feedback) one that came again couldn't be told from a new
            # one: it's gone from when it's sent, unless it surely didn't arrive
            once = not m.get("run")
            if once:
                self.taken.append(m)
            answer = _post(m, self.timeout)
            if not answer:
                self.unsure = answer is None
                if once and answer is not None:
                    self.taken.remove(m)
                if answer == REFUSED:   # the ones behind it still go
                    self.refused.append(m)
                    continue
                return False
            if not once:
                self.taken.append(m)
        return True

    def left(self) -> list[dict]:
        """What is worth sending again of `waiting`, as far as anyone knows by now."""
        return _without(self.waiting, [*self.taken, *self.refused])

    def going(self) -> list[dict]:
        """What's still being sent."""
        return [] if self.done else [m for m in [*self.waiting, *self.new]
                                     if m not in self.taken]

    def settle(self) -> None:
        """Put how it went in cfg (save it after): what arrived is gone, so is one that
        waited and is never wanted, what may have arrived waits as it is, and what surely
        didn't stays counted as before. Again later is fine: a send that was still going
        then is brought up to date."""
        with self.lock:
            self.settled = True
        cfg = self.cfg
        taken, done = list(self.taken), self.done
        if self.new and not self.cleared:
            left = [m for m in self.new if m not in taken]
            if len(left) < len(self.new) or self.unsure or not done:
                self.cleared = True
                if self.clear is not None:
                    self.clear()
                if not self._dropped():
                    cfg.stats_unsent = [*_unsent(cfg), *left]
        cfg.stats_unsent = _without(cfg.stats_unsent, [*taken, *self.refused])


_going: _Sending | None = None   # maybe_send's last one
_ones: list[_Sending] = []   # one-off events sent at once: on their way, or done and not looked at


def _send_one(events: list[dict], install: str = "", run: str = "") -> None:
    """Send one-off `events` now, on a thread. One that doesn't arrive is kept for the next
    count: remember() puts it in cfg, on the thread that owns it."""
    one = _Sending(None, _messages(events, install, run), TIMEOUT_S)
    _ones.append(one)
    one.start()


def _keep_ones(cfg, quitting: bool = False) -> list[_Sending]:
    """Move the one-off messages that didn't arrive to cfg.stats_unsent, MAX_UNSENT there at
    most. `quitting`: those still on their way too, and returned (_AtQuit looks again)."""
    going = [s for s in _ones[:] if not s.done]
    for s in _ones[:]:
        if s in going and not quitting:
            continue
        _ones.remove(s)
        _add_unsent(cfg, s.left())
    return going


def _add_unsent(cfg, messages: list[dict]) -> None:
    have = _unsent(cfg)
    cfg.stats_unsent = [*have, *messages[:max(0, MAX_UNSENT - len(have))]]


def _tagged(cfg) -> dict:
    """send()'s arguments for a send from this PC: its tag, and this start of the app."""
    return {"install": user_tag(install_id(cfg)), "run": RUN}


MEMORY_FULL = 90   # % of the PC's memory in use from which the count waits


def _memory_full() -> bool:
    """The PC is short of memory: Windows is swapping to disk, and even starting the
    count's thread could stall the window for many seconds. A PC that stays this full
    all day goes uncounted: fine, the count never slows anyone down."""
    from soundboard.core.diagnostics import hangwatch
    load = hangwatch.memory_load()
    return load is not None and load >= MEMORY_FULL


def maybe_send(cfg, on_sent=None, one: dict | None = None, app_dir: Path | None = None) -> None:
    """The daily count if it's due (or the event `one` now), on a thread, when it's allowed.
    Problems since the last send go too, due or not: note()d ones, and with `app_dir`
    the reports saved there.

    The thread only sends what was gathered here; cfg belongs to the UI thread, which
    keeps adding to the same stats_* fields (tab_opened, downloaded, remember). Once a
    count (not a `one`) went, or may have, `on_sent(apply)` is called on that thread: the
    caller runs apply() on the thread that owns cfg (the main window queues it to the UI
    thread), and apply clears exactly what was sent, keeping anything added meanwhile
    (_Sending.settle). Without on_sent, apply runs right there (a caller with no UI
    thread). One that got no answer goes first, as it was (_unsent)."""
    global _going
    if not enabled() or _off(cfg):
        return
    if not one and _going is not None:
        if not _going.done:   # the same counts are on their way: a later check sends the rest
            return
        _going.settle()   # its apply() may still be queued
    if not one and _memory_full():   # a later check sends it; an event goes anyway
        return
    now = time.time()
    settle(cfg, now)
    remember(cfg)
    if not cfg.stats_problems_seen:   # first run with this: older reports aren't news
        cfg.stats_problems_seen = now
    pending = [] if one else list(cfg.stats_events)   # remember() made it a clean list
    taken, since = pending[:], cfg.stats_problems_seen
    open_tick(cfg)
    base = hits(cfg, now, one)   # the daily count or the event; problems join on the thread
    waiting = [] if one else _unsent(cfg)
    if not base and not pending and not waiting and app_dir is None:
        return
    daily = bool(base) and base[0]["name"] == DAILY
    tabs = [e["attrs"]["tab"] for e in base if e["name"] == TAB]
    uses = {e["attrs"]["feature"]: e.get("count", 1) for e in base if e["name"] == FEATURE_USED}
    on = [e["attrs"]["feature"] for e in base if e["name"] == FEATURE_ON]
    plays = total_plays(cfg)
    opened = cfg.stats_open_s or 0
    launches = cfg.stats_launches or 0
    downloads = cfg.stats_downloads or 0
    netlog.cause(FEATURE, "Anonymous usage count" + (f" ({one['name']})" if one
                                                     else " (once a day)" if daily
                                                     else " (problems)"))
    tag = _tagged(cfg)
    if one:
        _send_one(base, **tag)
        return

    def clear():   # on the thread that owns cfg: only what this count took
        if daily:
            cfg.stats_sent = now
            cfg.stats_tabs = [t for t in cfg.stats_tabs if t not in tabs]
            _forget_uses(cfg, uses)
            cfg.stats_on_said = on
            cfg.stats_plays = plays
            cfg.stats_open_s = max(0.0, (cfg.stats_open_s or 0) - opened)   # since then
            cfg.stats_launches = max(0, (cfg.stats_launches or 0) - launches)
            cfg.stats_downloads = max(0, (cfg.stats_downloads or 0) - downloads)
        cfg.stats_events = _without(cfg.stats_events, taken)
        cfg.stats_problems_seen = max(cfg.stats_problems_seen, newest[0])

    newest = [0.0]

    def build() -> list[dict]:   # the saved reports, on the thread: never touches cfg
        # the reports folder is read here, not on the UI thread that called: a send
        # follows each saved report, so it comes when the PC is already struggling
        extra, newest[0] = _with_reports(pending, app_dir, since)
        payload = [*base[:1], *extra, *base[1:]]   # as hits()
        return _messages(payload, **tag) if payload else []
    _going = _Sending(cfg, waiting, TIMEOUT_S, build, clear, on_sent or (lambda f: f()))
    _going.start()


def _forget_uses(cfg, uses: dict[str, int]) -> None:
    """Take what a send said out of cfg: uses added meanwhile stay for the next one."""
    counts = cfg.stats_use_counts if isinstance(cfg.stats_use_counts, dict) else {}
    left = {k: counts[k] - uses.get(k, 0) for k in counts
            if isinstance(counts[k], int) and counts[k] > uses.get(k, 0)}
    cfg.stats_use_counts = left
    cfg.stats_used = [k for k in cfg.stats_used if k not in uses or k in left]


def _waiting(cfg, now: float, app_dir: Path | None) -> tuple[list[dict], list[dict], float]:
    """The one-off and problem events waiting for a send: (the events, the ones taken
    from cfg.stats_pending, the newest report's time). Call after remember()."""
    if not cfg.stats_problems_seen:   # first run with this: older reports aren't news
        cfg.stats_problems_seen = now
    taken = list(cfg.stats_events)   # remember() just made it a clean list
    extra, newest = _with_reports(taken, app_dir, cfg.stats_problems_seen)
    return extra, taken, newest


def _with_reports(extra: list[dict], app_dir: Path | None,
                  since: float) -> tuple[list[dict], float]:
    """`extra` and the events for the reports saved in app_dir after `since`, the same one
    twice as one with a count, at most MAX_PROBLEMS different ones (one `problems_dropped`
    says how many more), and the newest report's time. Reads the disk: maybe_send calls it
    on its thread."""
    extra, skipped, newest = list(extra), [0], 0.0
    if app_dir is not None:
        found, newest = problems(app_dir, since, skipped)
        extra += found
    extra = usageevents.worst_first(merged(extra), MAX_PROBLEMS)
    dropped = skipped[-1] + sum(e.get("count", 1) for e in extra[MAX_PROBLEMS:])
    extra = extra[:MAX_PROBLEMS]
    if dropped:   # a bug in a loop: one count saying how many more
        extra.append(event("problems_dropped", count=dropped))
    return extra, newest


def _without(have, sent) -> list[dict]:
    """`have` with each of `sent` taken out once: any added meanwhile stay."""
    left = [e for e in (have if isinstance(have, list) else []) if isinstance(e, dict)]
    for e in sent:
        if e in left:
            left.remove(e)
    return left


GOING_WAIT_S = 0.5   # how long a quit waits for a count that was already on its way
QUIT_WAIT_S = 2.0   # the longest a quit waits for at_quit's send (it runs while the rest closes)


def at_quit(cfg, app_dir: Path | None = None):
    """At a real quit: what's waiting for the next count, sent now, so the last day
    someone used the app isn't lost when they never start it again (or closed it
    within a minute of starting): the features used, the tabs opened, the one-off and
    problem events waiting, and the first-start event when the app is closed before its
    first daily count. Nothing when nothing waits, and never the daily count itself.

    With those, a `closing` event: the daily event's picture (about()) as it is now, and
    the features set up since that one (cfg.stats_on_said: said already). The daily count
    goes a minute into the day's first start, so for someone new it says no sounds and
    nothing set up, and many never send another. Its `played`, `open`, `downloads` and
    `launches` are since the last daily count, and the next one has them again.

    What goes moves from cfg's counts to cfg.stats_unsent here, as the message it will be
    sent as. Returns None when nothing goes, else the send: save cfg, then start() it, and
    finish() it later in the quit, on the thread that owns cfg. So however the quit ends
    (no answer in time, the app ended half way), the next send repeats that very message
    instead of counting the same things into a new one."""
    if not enabled() or _off(cfg):
        return None
    before = _going
    if before is not None:   # a count is on its way: what it took isn't counted again
        if not before.done:
            before.thread.join(quitclock.left(GOING_WAIT_S))
        before.settle()
    now = time.time()
    settle(cfg, now)
    remember(cfg)
    all_uses = _feature_uses(cfg)
    uses = {k: all_uses[k] for k in FEATURES if k in all_uses}
    tabs = [t for t in TABS if t in (cfg.stats_tabs if isinstance(cfg.stats_tabs, list)
                                     else [])]
    extra, taken, newest = _waiting(cfg, now, app_dir)
    # closed before the first daily count (60 s in): the first start still counts, marked
    # at_quit. Only at a real quit: a virus scanner's sandbox that kills the app isn't one
    first = ([] if cfg.stats_sent or cfg.stats_first_sent else
             [event("first_start", at=now, heard=heard_tag(cfg.stats_heard), at_quit=True)])
    payload = [*first,
               *(event(FEATURE_USED, at=now, count=n, feature=k) for k, n in uses.items()),
               *(event(TAB, at=now, tab=t) for t in tabs), *extra]
    if payload and len(_unsent(cfg)) < MAX_UNSENT:   # else they stay counted for later
        attrs, on = about(cfg, now)
        said = cfg.stats_on_said if isinstance(cfg.stats_on_said, list) else []
        new = [k for k in FEATURES if k in on and k not in uses and k not in said]
        payload += [event(CLOSING, at=now, **attrs),
                    *(event(FEATURE_ON, at=now, feature=k) for k in new)]
        cfg.stats_on_said = [*said, *new]
        cfg.stats_unsent = [*_unsent(cfg), *_messages(payload, **_tagged(cfg))]
        _forget_uses(cfg, uses)
        cfg.stats_tabs = [k for k in cfg.stats_tabs if k not in tabs]
        cfg.stats_events = _without(cfg.stats_events, taken)
        cfg.stats_problems_seen = max(cfg.stats_problems_seen, newest)
        cfg.stats_first_sent = cfg.stats_first_sent or bool(first)
    # (feedback has no run ID: ended half way, it'd go twice, so it waits for the next start)
    out = _without([m for m in _unsent(cfg) if m.get("run")],
                   before.going() if before is not None else [])
    ones = _keep_ones(cfg, quitting=True)   # still on their way: kept, not sent again now
    if not out and not ones and (before is None or before.done):
        return None
    netlog.cause(FEATURE, "Anonymous usage count (at quit)")
    return _AtQuit(cfg, out, before, ones)


class _AtQuit(_Sending):
    """at_quit's send. `before`: a count that was still on its way when the app closed.
    `ones`: one-off events that were."""

    def __init__(self, cfg, out: list[dict], before: _Sending | None,
                 ones: list[_Sending]):
        super().__init__(cfg, out, QUIT_WAIT_S)
        self.before, self.ones, self.end = before, ones, 0.0

    def start(self) -> None:
        self.end = time.monotonic() + QUIT_WAIT_S
        super().start()

    def finish(self) -> bool:
        """Wait what's left of QUIT_WAIT_S. True when what waits in cfg changed (something
        arrived): save it."""
        for s in (self, *self.ones):
            s.thread.join(quitclock.left(max(0.0, self.end - time.monotonic())))
        had = self.cfg.stats_unsent
        if self.before is not None:
            self.before.settle()
        self.settle()
        for s in self.ones:
            left = s.left()
            self.cfg.stats_unsent = _without(self.cfg.stats_unsent, _without(s.waiting, left))
            _add_unsent(self.cfg, _without(left, self.cfg.stats_unsent))
        return self.cfg.stats_unsent != had


def step(cfg, name: str, on_sent=None) -> None:
    """A new install's first time doing `name` (one of STEPS): sent right away, once.
    A copy counted before these existed never sends them (settle)."""
    if name not in STEPS or not enabled() or not allowed():
        return
    settle(cfg, time.time())
    if name in cfg.stats_steps:
        return
    cfg.stats_steps = [*cfg.stats_steps, name]
    maybe_send(cfg, on_sent, one=event("step", step=name))


def improve(cfg, picks, other: str = "", bugs: str = "") -> bool:
    """The feedback box's "What would you improve?" picks, sent now as `improve` events:
    `pick` (names from IMPROVE only), `more` their follow-up ticks (`sounds/memes` in
    `picks`, names from IMPROVE_MORE only) and `said` what was typed under Other or Fewer
    bugs (other_tag, BUGS_MAX for bugs). Anonymous: they go with a one-off random ID made
    for this send and no run, never this PC's stats_id, so they can't be linked to the
    daily count or to each other. False when nothing can be sent (usage count off, offline,
    running from source)."""
    events = []
    for k in IMPROVE:
        if k not in picks:
            continue
        events.append(event("improve", pick=k, said=other_tag(other) if k == "other" else ""))
        events += [event("improve", pick=k, more=sub) for sub in IMPROVE_MORE.get(k, ())
                   if f"{k}/{sub}" in picks]
        said = other_tag(bugs, BUGS_MAX) if k == "bugs" else ""
        if said:
            events.append(event("improve", pick="bugs", said=said))
    if not events or not enabled() or not allowed():
        return False
    tag = user_tag(uuid.uuid4().hex)   # never install_id(cfg): the box says it is not linked
    netlog.cause(FEATURE, "Anonymous usage count (feedback picks)")
    _send_one(events, install=tag)
    return True


SURVEY = ("shown", "dismissed", "positive", "negative",   # feedback events' `what`
          "uninstall-shown", "uninstall-yes", "uninstall-keep", "uninstall-dismissed")


def survey(sid: str, what: str, said: str = "") -> bool:
    """*Enjoying Onion Board?* (ui/window/enjoycontrol.py): a `feedback` event, `what` one
    of SURVEY, with what they typed under a thumb as `said` (other_tag). `sid` is a random
    ID the card made, never this PC's stats_id. False when nothing can be sent (usage count
    off, offline, running from source)."""
    if what not in SURVEY or not enabled() or not allowed():
        return False
    tag = other_tag(said) if what in ("positive", "negative") else ""
    netlog.cause(FEATURE, "Anonymous usage count (feedback)")
    _send_one([event("feedback", what=what, said=tag)], install=user_tag(sid))
    return True


def send_now(cfg, one: dict) -> bool:
    """Send event `one` and wait for it (the uninstaller's `--uninstall-count`)."""
    if not enabled() or not allowed():
        return False
    netlog.cause(FEATURE, f"Anonymous usage count ({one['name']})")
    return send(hits(cfg, time.time(), one), **_tagged(cfg))
