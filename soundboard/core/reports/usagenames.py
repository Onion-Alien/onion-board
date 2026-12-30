"""Every name the usage count (core/reports/usage.py) may send: the tabs, the features (`FEATURES`),
the reasons a download or the mic effect failed, the first steps, the routes, the Improve
box's picks and the patterns a language or Twitch login must match. `usage` re-exports
them."""
from __future__ import annotations

from soundboard.core.community import achievements
from soundboard.core.reports.usagetags import DL_SITES, SEARCH_SITES


# the tabs whose use is counted (tabinfo.TAB_KEYS); anything else is never sent
TABS = ("sounds", "radio", "apps", "triggers", "voice", "setup", "store", "pocket", "autoplay",
        "upnext")
_TOGGLE_TABS = ("radio", "apps", "triggers", "voice", "store", "pocket", "autoplay", "upnext")
# the Onion Watch add-on's feature names (onionwatch/core/usage.py USED + SET_UP)
TRIGGERS_FEATURES = (
    "watching", "went-off", "test", "cut-from-window", "picture-file", "paste-picture",
    "area-trigger", "duplicate", "pick-windows", "pack-export", "pack-import",
    "history", "restore-deleted",
    "mode-appear", "mode-vanish", "mode-change", "mode-still", "mode-colour", "ring",
    "several-places", "every-copy", "area", "hold", "quiet-in-front", "own-interval",
    "categories", "profiles", "view-pads", "view-cards")
# the voice changer's built-in voices (voicefx/builtin/presets.py PRESETS, as voice_slug
# writes them) and the AI voices that come with the add-on (speech/ai/aivoicelist.py BUILT_IN
# ids): which one was switched on. A voice someone made or imported is only "own"
VOICES = ("chipmunk", "deep-voice", "high-voice", "male-voice", "demon", "robot", "talkbox",
          "autotune", "masked-caller", "anonymous", "secret-detective", "dark-lord", "hothead",
          "alien", "ghost", "walkie-talkie", "old-telephone", "megaphone", "stadium-announcer",
          "cave", "singing-monk", "dalek", "haunted-radio", "underwater", "podcast-voice",
          "drunk", "rollercoaster", "running-out-of-steam", "helium-leak", "pitch-roulette",
          "staircase", "shouty-squeak", "choir", "goblin", "fairy", "zombie", "evil-twin",
          "giant", "mecha",
          "ship-computer", "pilot", "drive-thru-speaker", "old-film", "cathedral", "nightcore",
          "slowed-reverb", "cat", "dog", "goat", "duck", "pig", "sheep", "cow", "farm",
          "ear-destroyer", "virtual-idol", "80s-robot", "glitch", "8-bit", "critter-chatter",
          "fart", "drum-kit", "whistle", "kazoo",
          "velvet-marquee", "blade-flutter", "canyon-relay", "loose-jack", "lobby-buzz",
          "peel-squeal", "balloon-lilt", "turnip-trader", "iron-carapace", "hellwave-am",
          "swarm-chorus", "prism-arpeggio", "double-decker", "pixel-pipers", "rubber-reed",
          "quiverglass", "neon-ripple", "crooked-cap", "circuit-ferret", "amp-scuff",
          "tilted-big-top")
AI_VOICES = ("bear", "duke", "brick", "max", "riley", "atlas", "sarge", "moose", "bjorn", "hank",
             "finn", "river", "ivy", "sage", "nova", "pixie", "nana", "zoe", "onyx", "luna",
             "vera", "poppy", "willow", "hazel", "daisy", "squeak", "bean", "milo", "kiwi",
             "titan", "kodiak", "bruno", "arthur", "cole", "vance", "leo", "toby", "ash", "sky",
             "raven", "margo", "claire", "ruby", "faye", "chloe", "pip", "ziggy", "pebble",
             "grimm", "drake")
OWN_VOICE = "own"
# what a phone remote add-on's request did, by part of the app (control/api/remote.py
# PHONE_PARTS): a button pressed there, never a page only reading what's on
PHONE_PARTS = ("pads", "queue", "replay", "sound", "voice", "radio", "apps", "setups", "hotkeys")
# the Voice tab's tabs (features/voice/voicepanel.py VoicePanel._section keys)
VOICE_TABS = ("fx", "ai", "speak", "mixes")
# The Mic effect card's actions (audiorecovery.py; "cleanup-none" counts as cleanup)
RECOVERY = ("install", "repair", "update", "reinstall", "cleanup", "remove")
# why one of them failed: an install's reason (MIC_FAILS), or leftovers still there after
# a clean-up, the effect still on after a remove, an install the status didn't confirm,
# or an error in the app itself
RECOVERY_FAILS = ("leftovers", "not-removed", "unverified", "error")
# why a mic effect set-up failed, a click's or the repair-by-itself's (directmic.FAIL_KINDS:
# the admin prompt unanswered, the step not starting or stopping half-way, a silent mic,
# the helper not answering, no mic (and why: unplugged or off, two alike, unknown to
# Windows), no effect, the admin step's exit code 1-6, 8, 9 or 10, or another)
MIC_FAILS = ("unanswered", "no-start", "stuck", "silent", "no-helper", "no-mic",
             "no-mic-off", "no-mic-unsure", "no-mic-gone", "no-effect", "code-1", "code-2",
             "code-3", "code-4", "code-5", "code-6", "code-8", "code-9", "code-10",
             "code-other", "virtual-mic", "arm-pc")
# exit code 1 (the admin step raised): where in it (or that it logged nothing), what
# Windows said (or, with no error number, the kind of error) and its error number
# (directmic RAISED_WHERE / RAISED_WHAT / RAISED_ERR, read back from its log)
MIC_RAISED = ("at-register", "at-mic-settings", "at-ring", "at-files", "at-audio",
              "at-rights", "at-other", "at-unlogged", "denied", "in-use", "missing",
              "type", "value", "key", "attr", "index", "runtime", "assert", "os",
              "timeout", "memory", "ctypes", "other",
              "err-2", "err-3", "err-5", "err-32", "err-33", "err-87", "err-1224",
              "err-1314", "err-other", "err-none")
# exit code 6 (Windows' audio wouldn't stop): which of its services was still up, that
# it couldn't tell, or that the step logged nothing (directmic STUCK_WHICH, read back
# from the admin log)
MIC_STUCK = ("audio", "builder", "both", "unknown", "other", "unlogged")
# exit code 8 (the effect didn't start on its mic): what the effect's own log showed
# instead (with nothing in it: its DLL gone, Audio enhancements off, never a log), or
# that the step logged nothing (directmic UNSTARTED_WHY)
MIC_UNSTARTED = ("silent", "no-dll", "enh-off", "never-logged", "no-init", "unnamed",
                 "other-mics", "other", "unlogged")
# what kind of mic it didn't start on (micstate.mic_kind)
MIC_KINDS = ("usb", "bluetooth", "built-in", "virtual", "other")
# whose virtual mic the effect went on, or didn't start on (directmic.VIRTUAL_APPS)
VIRTUAL_MIC_APPS = ("nvidia-broadcast", "voicemod", "audiorelay", "krisp", "easeus", "steam",
                    "droidcam", "mixline", "maono", "rtx-voice", "ivcam", "virtual-desktop",
                    "iriun", "asus", "sonar", "voicemeeter", "other")
# why a download from a link or search failed (errors.download_reason): the kind only
DL_FAILS = ("private", "age", "bot", "members", "region", "gone", "no-formats", "429",
            "403", "5xx", "stalled", "timeout", "cut-off", "offline", "proxy", "sign-in",
            "too-big", "no-downloader", "disk-full", "no-ffmpeg", "tls", "drm",
            "home", "unsupported", "other")
# why the mic effect still wasn't working when the wait after its set-up ran out
# (statuscontrol._no_load_why): sent elsewhere since, Windows took it off, not on the
# mic, the board's sending into it not open, or open but the effect never ran
MIC_NO_LOAD = ("off-route", "wiped", "not-on", "no-stream", "not-running")
# why Windows isn't running the mic effect while the mic is open (miccontrol.
# _not_running_why): Smart App Control on, Voice Clarity or "Audio enhancements: off" on
# that mic, a processor it isn't built for (ARM), none of those and it never ran on this
# PC, or none and it did run before
MIC_NOT_RUNNING = ("sac", "arm-pc", "clarity", "enh-off", "never-ran", "stopped")
# why "Remove the virtual cable" failed (engine/mic/cableremove.FAILS): its setup program
# isn't there, a No at Windows' prompt, nobody answered it, Windows couldn't start it, it
# didn't finish in time, Windows still lists the cable, or an error in the app itself
CABLE_REMOVE_FAILS = ("no-setup", "declined", "unanswered", "no-start", "unfinished",
                      "still-there", "error")
# how the setup guide's mic test went when its step was left (features/setup/wizard/setupwizard.py):
# the level bar heard them, the mic opened but picked up no more than a room (or they said
# nothing), more than that but under talking (too quiet), nothing at all (muted, switched
# off, or noise removal holding it shut), it wouldn't open, there was no mic, or not heard
# while Windows' privacy settings keep apps off the mic (micstate.windows_blocks_mic)
MIC_TESTS = ("heard", "silent", "quiet", "no-sound", "no-open", "no-mic", "blocked")
# a pad's "On press" modes other than the default (library.MODES, without "restart")
PRESS_MODES = ("overlap", "toggle", "solo", "queue")
# the add-ons with install steps (their module.json id); any other is "other"
ADDONS = ("ai-voices", "live-voice", "clip-voices", "pocket-tts", "voice-import",
          "voice-trainer", "other")
# why an add-on's install failed (modules._install): add-ons switched off, no Python
# for it (pyget), a step that wouldn't start, its venv / pip / model download step
# failing, another step, a step stopped for taking too long (the model download's
# apart), or an error in the app itself
ADDON_FAILS = ("off", "python", "run", "venv", "pip", "download", "step", "timeout",
               "download-timeout", "other")
# the free sound packs (soundboard.sounds.boards.packs BUILT_IN ids); any other is "other"
PACKS = ("memes", "gaming", "tv-movies", "anime", "sports", "streamer", "esports", "general",
         "podcast", "halloween", "gm-starter", "other")
# the kinds of voice server Add a voice server offers (speech/voices/customvoices.py PRESETS)
VOICE_SERVERS = ("kokoro", "alltalk", "openedai", "other")
# the AI services Describe a voice offers (online/services/aichat.py SERVICES ids)
AI_SERVICES = ("openai", "anthropic", "gemini", "openrouter")
# why Describe a voice failed (online/services/aichat.py AskError.kind): what was typed
# can't be a key and wasn't sent, a key the service refused, an account out of credit or
# at its spending limit, a 403 about something else,
# rate limit, 5xx, other HTTP status, connection error, offline/switch off,
# unreadable or empty reply, or an unexpected error
VOICE_DESCRIBE_FAILS = ("key-not-sent", "auth", "no-credit", "403", "429", "5xx", "http",
                        "network", "offline", "bad-reply", "error")
# Autoplay: presets (features/autoplay/tab.py), schedules (model.WHEN), events (model.EVENTS)
AUTOPLAY_PRESETS = ("silence", "all", "times", "event", "scratch")
AUTOPLAY_WHEN = ("random", "same", "times", "nonstop", "event")
AUTOPLAY_EVENTS = ("game", "mic", "talk", "play")
# the overlay's added buttons (features/sounds/overlays/overlaylayout.py EXTRAS, without "do:")
OVERLAY_BUTTONS = ("random", "last", "skip", "louder", "quieter", "prevpage", "nextpage",
                   "prevcat", "nextcat", "clean", "randomvoice", "saybox", "sayclip", "replay",
                   "shut")
# App size in Bun's menu (ui/window/appearance/windowsizes.py names())
WINDOW_SIZES = ("full", "normal", "small", "mini", "phone")
# the Community tab's other sites (online/services/sites.py NAMES)
STORE_SITES = ("myinstants", "freesound", "soundbible")
# Voice trainer failure kinds (features/voice/ai/trainvoicesection.py)
VOICE_TRAIN_FAILS = ("memory", "gpu", "trainer", "numbers", "start", "export", "other")
# Voice model import kinds (speech/ai/aivoiceimport.py Found.kind)
VOICE_IMPORT_KINDS = ("beatrice", "rvc")
# the Live controls' tabs (features/voice/presets/livesetups.py)
LIVE_TABS = ("sounds", "radio", "apps")
# the Live controls' sliders and switches (features/effects/speedpitch.py; the effects by their
# liveknobs.PARAMS keys, "crunch" being Distortion)
LIVE_CONTROLS = ("speed", "pitch", "keep-pitch", "redline", "repeat", "reset",
                 *(f"fx-{k}" for k in ("bass", "treble", "muffle", "reverb", "echo", "crunch",
                                          "volume")))
# their effect presets (engine/dsp/liveknobs.py PRESETS, as dashed words); any other is "other"
LIVE_PRESETS = ("nightcore", "slowed-reverb", "bass-boosted", "chipmunk", "deep-voice",
                "underwater", "other")
# what was done to a Voice tab recording or an Apps tab saved clip (features/apps/clipshelf.py)
CLIP_ACTIONS = ("play", "mic", "add", "copy", "delete")
# Bun's games (ui/bun/games/bunpong.py games()); any other is "other"
BUN_GAMES = ("pong", "dodge", "homerun", "whack", "other")
# the rare loading screens (ui/bun/brand/splashacts.py RARES' keys)
SPLASH_RARES = ("gold", "ice", "galaxy", "rainbow")
# Edit sound's settings, as counted when a save changed them (EditDialog._count_saved)
EDIT_SETTINGS = ("name", "colour", "picture", "hotkey", "press", "loop", "hold", "only-them",
                 "volume", "trim", "speed", "pitch", "keep-pitch", "knobs", "boost",
                 "reverse", "eq", "effects", "voice", "fades", "wait", "cooldown")
# Settings' pages (settings.SettingsDialog's page keys, without Show advanced)
SETTINGS_PAGES = ("audio", "appearance", "hotkeys", "tabs", "storage", "general", "about",
                  "overlay", "privacy", "connection", "data", "updates", "help",
                  "remote", "achievements")
# what else is counted, only ever these names (see the docstring)
FEATURES = ("add-files", "youtube", "record", "clip", "clip-editor", "import-board",
            "voice-changer", "text-to-speech", "hotkeys", "phone-remote", "also-send",
            # which voice was switched on: one of the app's own by name, any other as "own"
            *(f"voice-used-{k}" for k in (*VOICES, OWN_VOICE)),
            *(f"ai-voice-used-{k}" for k in (*AI_VOICES, OWN_VOICE)),
            # what a phone remote add-on was used for (PHONE_PARTS)
            *(f"phone-{k}" for k in PHONE_PARTS),
            # + More tabs: opened it, added a tab from it, or closed it adding none; and
            # a tab hidden from its right-click menu
            "more-tabs-opened", "more-tabs-closed",
            *(f"more-tabs-added-{k}" for k in _TOGGLE_TABS),
            *(f"tab-hidden-{k}" for k in _TOGGLE_TABS),
            # The Pocket tab: an install or update started from the app, its result, and removal.
            "pocket-get", "pocket-installed", "pocket-install-failed",
            "pocket-update", "pocket-updated", "pocket-update-failed", "pocket-removed",
            # the Store tab: a sound heard, added to the board, voted on, or shared
            "store-heard", "store-added", "store-voted", "store-shared",
            # its Voices: a community voice taken into yours, or one of yours shared
            "store-voice-added", "store-voice-shared",
            # its Overlays: a layout added to yours, or one of yours shared (or that failing)
            "store-overlay-added", "store-overlay-shared", "store-overlay-failed",
            # the tabs the first start's last step started with, as the old "What's it
            # for?" answers (lookstep.use_for: "custom" for any other mix), or the
            # guide closed before that step; its "Set up Discord" ticked at Finish
            *(f"use-{k}" for k in ("normal", "streamer", "games", "all", "custom", "skipped")),
            "setup-discord",
            # the setup guide closed on one of its device steps (where people give up),
            # its send step skipped, finished sending or not
            *(f"setup-closed-{k}" for k in ("mic", "headphones", "send", "look", "last")),
            "setup-skipped-send", "setup-finished", "setup-finished-not-sending",
            "mic-later-install",
            # the Triggers tab's Add Onion Watch window: shown, Add clicked, closed
            "watch-prompt-shown", "watch-prompt-get", "watch-prompt-closed",
            # Get FFmpeg clicked / failed; a file that couldn't play without it
            "get-ffmpeg", "get-ffmpeg-failed", "needs-ffmpeg",
            # a song stood still until its file could be read (a slow drive): the minutes
            # with SONG_WAIT_S or more of that (engine/playback/enginedevices.py)
            "song-waited-for-drive",
            # the link download bar: Cancel, Retry, shrunk to one line
            "dl-cancel", "dl-retry", "dl-bar-small",
            # a downloaded sound's source: Open on <site>, Copy link, Details, its info
            # deleted, and Remember where it came from switched off (features_now)
            "source-open", "source-copy-link", "source-details", "source-deleted",
            "source-off",
            # the Apps tab: a card or section dragged, a category added / renamed /
            # deleted, and own categories set up (features_now); a program's window shown
            "apps-reorder", "apps-category-added", "apps-category-renamed",
            "apps-category-deleted", "apps-own-categories", "apps-window-view",
            # Settings' search box used, and a search that found nothing
            "settings-search", "settings-search-nothing",
            # the mini player's mic mute switch; the setup guide opened from Setup; the
            # mini player turned into Bun (ui/bun/alive/bunmode.py)
            "mini-mic-mute", "setup-guide-opened", "bun-mode",
            # The in-game overlay and its own switches.
            "overlay-opened", "overlay-blind", "overlay-live", "overlay-mic", "overlay-voice",
            "overlay-preset-switched",
            # the side rail: Ctrl+1-9 / Ctrl+Tab, a tab given its own key, the version
            # clicked for What's new, kept shut (features_now)
            "tab-keys", "tab-key-set", "whats-new", "rail-shut",
            # the wheel pressed to scroll by moving the mouse
            "middle-scroll",
            # Show more under web search results; a pad's
            # Edit: Effects tab, a picture from a file or a link
            "search-show-more", "pad-effects", "pad-picture-file",
            "pad-picture-link",
            # Edit sound: opened, saved (from Simple or Advanced, or as a copy), a chip
            # of its summary's ×, a preset picked; and on Save, which of its settings
            # were changed (EditDialog._count_saved): what Simple should show
            "edit-opened", "edit-saved", "edit-advanced-saved", "edit-copy",
            "edit-summary-off", "edit-preset",
            *(f"edit-{k}" for k in EDIT_SETTINGS),
            # Edit sound: Undo / Redo, its player used (editplayer.py), the waveform's ruler
            # clicked or dragged to seek, the big one zoomed; a splice marked, one played on
            # its own, Combine splices into a new pad or this one (splicepanel.py); a
            # splice clicked to give it effects of its own, saved as a pad of its own or
            # copied from its menu; a fade dragged by its grip on the waveform
            "edit-undo", "edit-redo", "edit-player", "edit-wave-seek", "edit-wave-zoom",
            "edit-splice-marked", "edit-splice-play", "edit-splices-new",
            "edit-splices-replace", "edit-splice-own", "edit-splice-pad",
            "edit-splice-copy", "edit-wave-fade", "edit-wave-point",
            # the Triggers tab (the Onion Watch add-on) says which of its features were
            # used or are set up (triggershost.BoardHost.count): onionwatch/core/usage.py's
            # FEATURES, keep in step
            *(f"triggers-{k}" for k in TRIGGERS_FEATURES),
            # the Easter eggs, to see if anyone finds them: Pong with Bun opened, left
            # before the end, won or lost; sleepy Bun woken
            "egg-pong-opened", "egg-pong-quit", "egg-pong-won", "egg-pong-lost",
            "egg-bun-woken",
            # sounds fetched from a link or a web search (features/sounds/linkbar.py): the site
            # (DL_SITES), a pasted link or a search pick, Add as sound or Play once, one
            # waiting in the queue, a pick already in the library, and the sites that
            # failed. Never the link, title or search words
            *(f"dl-{k}" for k in DL_SITES),
            "dl-link", "dl-search", "dl-add", "dl-play", "dl-queue", "dl-already-have",
            *(f"dl-failed-{k}" for k in DL_SITES), *(f"dl-failed-why-{k}" for k in DL_FAILS),
            # a failed download that worked when tried again by itself (ytdl.download_audio)
            "dl-retried-ok",
            # a Play / Add that started from its card's look-up made on hover (ytahead)
            "dl-ahead",
            # FFmpeg got by the app itself while it loads (not a click), and that failing
            "get-ffmpeg-auto", "get-ffmpeg-auto-failed",
            # ...and how else a get ends, by itself or a click: it worked, Stop, not
            # allowed (a switch, Low data, Don't ask again), the app closed meanwhile;
            # still going after 5 minutes; links that needed it downloaded again
            "ffmpeg-got", "get-ffmpeg-stopped", "get-ffmpeg-held", "get-ffmpeg-cut",
            "get-ffmpeg-slow", "dl-after-ffmpeg",
            "ffmpeg-broken", "ffmpeg-recovered",
            # the mic effect: put on by a click, put back by itself after Windows took it
            # off, updated; No to Windows' admin prompt; a click's set-up failed; the
            # fix-by-itself failed; on, but not working when the wait ran out; Windows took
            # it off (found by the app); and the mic helper set up (features_now); and
            # why a set-up or the fix-by-itself failed (MIC_FAILS: a fixed word, never
            # the message)
            "mic-effect-on", "mic-effect-stream-slot", "mic-effect-on-virtual",
            # Virtual mic advice: which way forward was chosen, never the mic name.
            "virtual-mic-warning", "virtual-mic-use-real", "virtual-mic-retry",
            "virtual-mic-try-anyway", "virtual-mic-use-cable",
            # The same for a mic whose own driver doesn't run the mic effect.
            "driver-mic-warning", "driver-mic-try-anyway", "driver-mic-use-cable",
            "mic-effect-fixed", "mic-effect-updated", "mic-effect-said-no",
            "mic-effect-failed", *(f"mic-effect-failed-{k}" for k in MIC_FAILS),
            "mic-effect-fix-failed", *(f"mic-effect-fix-failed-{k}" for k in MIC_FAILS),
            "mic-effect-no-load", *(f"mic-effect-no-load-{k}" for k in MIC_NO_LOAD),
            "mic-effect-not-running",
            *(f"mic-effect-not-running-{k}" for k in MIC_NOT_RUNNING),
            "mic-effect-ran-again-repair", "mic-effect-ran-again-itself",
            # ...and the virtual cable carries the sounds until it runs
            "mic-effect-cable-instead",
            "mic-effect-taken-off", "mic-helper",
            *(f"mic-effect-code-1-{k}" for k in MIC_RAISED),
            *(f"mic-effect-code-6-{k}" for k in MIC_STUCK),
            *(f"mic-effect-code-8-{k}" for k in MIC_UNSTARTED),
            *(f"mic-effect-code-8-on-{k}" for k in MIC_KINDS),
            *(f"mic-effect-on-virtual-{k}" for k in VIRTUAL_MIC_APPS),
            *(f"mic-effect-code-8-on-virtual-{k}" for k in VIRTUAL_MIC_APPS),
            # the helper's step raised and Windows' prompt was asked instead, and where
            # the helper's raised (MIC_RAISED)
            "mic-effect-helper-fallback",
            *(f"mic-effect-helper-code-1-{k}" for k in MIC_RAISED),
            # Onion Board's own update: the download cancelled or failed, the installer
            # wouldn't start, Copy error, Later at "Restart now", one that didn't finish,
            # one installing itself as the app started; Repair, on the card about one of
            # the app's own files missing or damaged
            "update-cancelled", "update-download-failed", "update-install-failed",
            "update-copy-error", "update-later", "update-didnt-finish", "update-auto",
            "app-repair",
            # On Air switched off / on by a click, a line of the On Air card clicked; a
            # proxy, Tor or Offline mode set (features_now)
            "on-air-off", "on-air-on", "on-air-line", "net-proxy", "net-tor", "net-offline",
            # the playing sound's picture behind the board (features_now)
            "playing-bg",
            # the Voice tab's own tabs clicked (VOICE_TABS); Speak in switched on
            *(f"voice-tab-{k}" for k in VOICE_TABS), "translate-on",
            # Radio: a station played, a station that wouldn't play, the list down
            "radio-played", "radio-failed", "radio-list-down",
            "radio-refused-stations",
            # Settings' Mic effect card: what was run on a mic, No to Windows' prompt for
            # it, and it failing (and why: MIC_FAILS, RECOVERY_FAILS)
            *(f"recovery-{k}" for k in RECOVERY), "recovery-said-no", "recovery-failed",
            *(f"recovery-failed-{k}" for k in (*MIC_FAILS, *RECOVERY_FAILS)),
            *(f"recovery-code-8-{k}" for k in MIC_UNSTARTED),
            # a file import stopped from its card; one that skipped some files; one with
            # sounds that were on the board already
            "import-stopped", "import-skipped", "import-dupes",
            # Pause and Stop all (the side menu, a hotkey), and the taskbar preview's
            # buttons; a sound set to a press mode other than the default one at a time
            # (features_now, SoundMeta.mode)
            "pause", "stop-all", "taskbar-buttons",
            *(f"press-{k}" for k in PRESS_MODES),
            # an add-on with install steps (ADDONS) set up or failing to (and why:
            # ADDON_FAILS), Repair, and a Python got for it (soundboard.online.tools.pyget)
            # or that failing
            *(f"addon-installed-{k}" for k in ADDONS), *(f"addon-failed-{k}" for k in ADDONS),
            *(f"addon-failed-{k}-{r}" for k in ADDONS for r in ADDON_FAILS),
            "addon-repaired", "addon-got-python", "addon-python-failed",
            # a restore point saved before an update; a restore point put back
            "restore-point-update", "restore-point-used",
            # unticking Others hear it while the mic effect isn't on: the pop-up saying it
            # can't mute yet, and its Set it up
            "mute-warning-shown", "mute-warning-setup",
            # the voice changer: a group or Favorites picked, a voice starred, Make it
            # yours opened, Randomize, Save as a voice, a share code copied or imported
            "voice-group", "voice-favorite", "voice-tweak", "voice-random", "voice-saved",
            "voice-code-shared", "voice-code-imported",
            # the Random voice card (or its key) and a voice changer voice's Hear it
            "voice-roll", "voice-hear",
            # a voice's recordings came from the backup, and why our site couldn't give them
            # (critters.backup_why)
            *(f"voice-sounds-backup-{k}" for k in DL_FAILS),
            # Describe a voice (AI): opened, succeeded (and which service: AI_SERVICES), or
            # failed (and why: VOICE_DESCRIBE_FAILS) — never the description or the key
            "voice-describe-opened", "voice-describe-made",
            *(f"voice-describe-made-{k}" for k in AI_SERVICES),
            # Google Gemini refused the request in its new form and took the older one
            "voice-describe-older",
            # the AI service was busy and answered after a wait; Google Gemini's model
            # stayed busy and its lighter one answered
            "voice-describe-waited", "voice-describe-lighter",
            "voice-describe-failed",
            *(f"voice-describe-failed-{k}" for k in VOICE_DESCRIBE_FAILS),
            # Computer voices to download: the list opened, a voice heard, downloaded or
            # removed, a downloaded voice's card, Get AI voices from the list
            "computer-voices-list", "computer-voice-hear", "computer-voice-download",
            "computer-voice-remove", "computer-voice-card", "computer-voices-get-addon",
            # Edit voice's Reset, Mix in a voice, and Edit voice from a card's right-click
            "voice-edit-reset", "voice-mix-in", "voice-edit-menu",
            "voice-edit-starter", "voice-edit-dial",
            "voice-edit-advanced", "voice-edit-compare", "voice-layer-added",
            "voice-layer-removed", "voice-layer-reordered", "voice-effect-reordered",
            "voice-effect-added", "voice-effect-duplicated",
            # a voice's bar: its pause button
            "voice-bar-pause",
            # the voice bar's Effects pop-up opened
            "voice-effects",
            # AI voices: switched on, a group picked, a voice starred, Hear it, one of
            # your own made (which voice: voice_used, above)
            "ai-voice", "ai-voice-group", "ai-voice-favorite", "ai-voice-hear",
            "ai-voice-made",
            # an AI voice card's right-click Edit voice
            "ai-voice-edit-menu",
            # a downloaded language's voice card picked on AI voices (never which one)
            "ai-voice-language",
            # Clean mic switched on (never how strong), its Hear the difference played, and
            # Open Clean mic in the box after Bun set Discord up
            "clean-mic", "clean-mic-test", "clean-mic-open",
            # Free packs: the window opened, a sample heard, a pack added (PACKS)
            "packs-opened", "pack-heard", *(f"pack-added-{k}" for k in PACKS),
            # ...a pack's Add pressed (so one left before it all came still counts), its
            # download failing, and a links pack with sounds asked for again later
            *(f"pack-started-{k}" for k in PACKS), "pack-failed", "pack-links-try-later",
            # a voice server's card clicked on AI voices and which kind of voice server
            # was added (VOICE_SERVERS)
            "voice-server-card",
            *(f"voice-server-added-{k}" for k in VOICE_SERVERS),
            # Edit sound moving on to the pad that started playing
            "edit-followed",
            # a custom colour from the colour wheel (a pad or a group of them)
            "custom-colour",
            # Settings: Show advanced opened, which pages were looked at (SETTINGS_PAGES)
            "settings-advanced", *(f"settings-page-{k}" for k in SETTINGS_PAGES),
            # yt-dlp's Update now, Reinstall, Force update, and one failing
            "ytdlp-update", "ytdlp-reinstall", "ytdlp-force", "ytdlp-failed",
            # the mic card saying the headset is unplugged, no sound came from the mic yet
            # (silent), it's open and nothing comes at all (no-sound); sound coming after
            # either; a mic that gave sound silent for a while (later: not said); and
            # silence right after a set-up
            "mic-unplugged", "mic-silent", "mic-silent-back", "mic-no-sound",
            "mic-no-sound-back", "mic-silent-later", "mic-silent-after-setup",
            # the mic check after a set-up (micprobe): its test sound heard in the mic,
            # missing, can't tell; another app's mic cut off by the set-up, back after
            # that app was told to restart its audio, or no answer (nobody talked)
            "mic-probe-heard", "mic-probe-missing", "mic-probe-unsure", "mic-probe-app-cut-off",
            "mic-probe-app-restarted", "mic-probe-app-unsure",
            # Voice Clarity or "Audio enhancements off" stopping the effect, undone by itself
            "mic-effect-unblock-clarity", "mic-effect-unblock-enh-off",
            # the mic needs one click on Repair: said on a card, and its button clicked
            "mic-repair-told", "mic-repair-told-clicked",
            # the setup guide's mic test, as it stood when its step was left (MIC_TESTS)
            *(f"mic-test-{k}" for k in MIC_TESTS),
            # a sound played at 0% Sounds volume (the warning), its Set to 100%; a
            # hotkey no keyboard can press or Windows keeps (Win+L) refused
            "sound-vol-0", "sound-vol-0-fixed", "hotkey-refused",
            # Cards or a list (features_now): the Sounds or Apps tab set to a list
            *(f"view-list-{k}" for k in ("sounds", "apps")),
            # hotkeys: the game no longer gets the key (Settings), a key for a voice
            # (both features_now)
            "hotkeys-share-off", "voice-hotkeys",
            # the voice leveler switched off; a sound with a voice laid over it, an AI
            # voice among them (all features_now)
            "voice-leveler-off", "sound-voice", "sound-ai-voice",
            # Live controls: a setup picked for sounds, the radio or programs (LIVE_TABS),
            # one speaking in another language; Not now on its "may take a while"
            # question; one cancelled while it got ready
            *(f"live-setup-{k}" for k in LIVE_TABS), "live-setup-language",
            "live-setup-said-no", "live-setup-cancel",
            # the Voice tab's setups: one saved, one renamed
            "voice-setup-saved", "voice-setup-renamed",
            # the Up next chip opened, its Clear, a row played now or dragged; the Live
            # switch's "muted a long time" ring
            "upnext-opened", "upnext-cleared", "upnext-play-now", "upnext-reordered",
            "muted-ring",
            # Up next as a tab: opened from the list's button, and on the rail at all
            # (features_now); its rows count as the list's do
            "upnext-tab-opened", "upnext-tab-on",
            # the first close's question: Keep running or Close fully
            "close-ask-keep", "close-ask-quit",
            # the tray's Voice changer menu: switched on / off, a voice picked, Clean mic
            # switched, an AI voice picked
            "tray-voice-toggle", "tray-voice-pick", "tray-clean-mic", "tray-ai-voice-pick",
            # What's new shown by itself after an update, and its Settings button
            "whats-new-shown", "whats-new-page",
            # Bun's games: which one was opened (BUN_GAMES; egg-pong-opened is any game)
            *(f"egg-game-{k}" for k in BUN_GAMES),
            # the Store tab's order (Trending is the default) and a category picked
            "store-sort-new", "store-sort-top", "store-sort-trending", "store-category",
            # the voice changer's Background on, with board sounds in it (features_now)
            "voice-background", "voice-background-sounds",
            # a category hidden from All (features_now); a My voice combos share code copied
            "hidden-from-all", "setup-code-shared",
            # the control API / a phone remote add-on actually answered a request; the
            # API's chat commands and alerts set up (features_now) and used: a chat
            # command, an alert, a donation's alert (never who, what or how much)
            "remote-used-api", "remote-used-phone", "api-chat-rules", "api-alerts",
            "api-chat-command", "api-alert", "api-alert-donation",
            # a rare loading screen came up (ui/bun/brand/splashacts.py RARES: Golden, Ice, Galaxy,
            # Rainbow Bun); Bun or Hoot clicked into saying a line
            *(f"splash-{k}" for k in SPLASH_RARES), "bun-talk", "hoot-talk",
            # a game run as admin in front with hotkeys set: the note, its Restart as admin
            "admin-game", "admin-restart",
            # the red "didn't work" card (ui/kit/dialogs/oops.py): Try again, Report a problem
            "oops-retry", "oops-report",
            # the Community tab's "store's down" page, and its down-for-maintenance one; a
            # web search's site down or turning requests away; a web search that failed
            # and why (DL_FAILS, as a download's)
            "store-down", "store-maintenance", "search-site-down",
            "search-failed", *(f"search-failed-why-{k}" for k in DL_FAILS),
            # ...and where: the site searched, or the site a pasted link is on (its name only)
            *(f"search-failed-on-{k}" for k in SEARCH_SITES),
            *(f"link-failed-on-{k}" for k in DL_SITES),
            # the setup guide's "almost done" note (closed while the mic is set up); the
            # cable's "only if you need it" box, and its Use my mic instead
            "setup-wait-note", "cable-confirm", "cable-confirm-mic",
            # the virtual cable removed from the Setup tab, or that failing (and why)
            "cable-removed", "cable-remove-failed",
            *(f"cable-remove-failed-{k}" for k in CABLE_REMOVE_FAILS),
            # the Voice tab saying no mic is open; one voice bar chip's close button
            "voice-no-mic", "voice-chip-off",
            # the Voice tab's Voices ON / OFF switch; a voice bar chip clicked on or off
            "voices-master", "voice-chip-toggle",
            # a background sound's ▶ heard before adding it; the mini player's Full board
            "voice-background-hear", "mini-full-board",
            # a deleted category's Undo; a sound played while muted (the note), its Go live
            "category-undo", "muted-note", "muted-go-live",
            "subcategory-drop",
            # Plain instead of Textured (features_now)
            "textures-off",
            # Live controls (features/effects/speedpitch.py): opened, and changed while open, on
            # the Sounds tab, the radio or the programs (LIVE_TABS); which control
            # (LIVE_CONTROLS) or preset (LIVE_PRESETS): names only, never the values
            *(f"live-opened-{k}" for k in LIVE_TABS), *(f"live-changed-{k}" for k in LIVE_TABS),
            *(f"live-{k}" for k in LIVE_CONTROLS), *(f"live-preset-{k}" for k in LIVE_PRESETS),
            # a preset of your own changed, then its Update or Reset (never its name)
            "live-mine-updated", "live-mine-reset",
            # Settings > Achievements: one earned (achieved(): its id, from the fixed list in
            # core/community/achievements.py), the filters used; pop-ups or their chime on
            # (features_now)
            *(f"ach-{a.id.replace('_', '-')}" for a in achievements.ALL),   # (ach_tag)
            "achievements-filter",
            "achievement-popups", "achievement-chime",
            # Lite mode on, Use less CPU picked by hand on or off (features_now); a slower
            # PC's Lite mode hint shown, and its Turn on
            "lite-mode", "light-voice-on", "light-voice-off", "lite-suggested",
            "lite-suggested-on",
            # Connect Twitch: signed in (features_now), Connect clicked, the sign-in
            # failing; a chat line or another event (an alert, channel points) from
            # Twitch; its step-by-step guide, its Copy AI prompt
            "twitch-connected", "twitch-login", "twitch-login-failed", "twitch-chat",
            "twitch-event", "twitch-guide", "twitch-prompt-copied",
            # the Voice tab's recordings and the Apps tab's saved clips: what was done to
            # one (CLIP_ACTIONS: played, sent through the mic, added to Sounds, copied,
            # deleted)
            *(f"voice-rec-{k}" for k in CLIP_ACTIONS), *(f"saved-clip-{k}" for k in CLIP_ACTIONS),
            # a voice searched for (never the words); the Stream Deck plugin answered;
            # Play next on a Community tab card; Edit sound's Reset effects
            "voice-search", "remote-stream-deck", "store-play-next", "pad-effects-reset",
            # Windows started the app again after it crashed or hung
            "crash-restarted",
            # one of the app's own files couldn't be loaded, and could a moment later
            "start-file-back",
            # the onion on Settings > About: poked, ate the window, given back early
            "egg-onion-poked", "egg-onion-eaten", "egg-onion-please",
            # Settings > About's Star on GitHub; the mic helper switched off (Don't ask for
            # admin each time: features_now)
            "github-star", "mic-helper-off",
            # Autoplay tab: saved autoplays (features_now), created (+ preset), started
            # (+ schedule and event kind), played a sound, skipped to next, duplicated,
            # or stopped itself on error
            "autoplay-configured", "autoplay-created",
            *(f"autoplay-preset-{k}" for k in AUTOPLAY_PRESETS),
            "autoplay-started", *(f"autoplay-when-{k}" for k in AUTOPLAY_WHEN),
            *(f"autoplay-event-{k}" for k in AUTOPLAY_EVENTS),
            "autoplay-played", "autoplay-next",
            # its Up next list: opened, a row played now, taken out or dragged
            "autoplay-upnext-opened", "autoplay-upnext-play-now", "autoplay-upnext-removed",
            "autoplay-upnext-reordered",
            "autoplay-duplicated", "autoplay-stopped-error",
            # Voice from a clip: clip added / failed / removed
            "clip-voice-added", "clip-voice-add-failed", "clip-voice-removed",
            # Pocket TTS: clip voice made / failed, sample heard, removed, card clicked
            "pocket-tts-made", "pocket-tts-make-failed", "pocket-tts-hear",
            "pocket-tts-removed", "pocket-tts-card",
            # Voice trainer: wizard opened, training started / resumed / stopped, voice
            # made, or failed (and why: VOICE_TRAIN_FAILS)
            "voice-train-opened", "voice-train-started", "voice-train-resumed",
            "voice-train-stopped", "voice-train-made", "voice-train-failed",
            *(f"voice-train-failed-{k}" for k in VOICE_TRAIN_FAILS),
            # Import a voice model (Beatrice / RVC): started, done (+ kind), failed,
            # stopped, or file refused
            "voice-import-started", "voice-import-done",
            *(f"voice-import-done-{k}" for k in VOICE_IMPORT_KINDS),
            "voice-import-failed", "voice-import-stopped", "voice-import-refused",
            # Resource monitor: popup opened, manual Release RAM, tab unloaded, and
            # automatic RAM release interval configured (features_now)
            "resource-monitor-opened", "resource-ram-released", "resource-tab-unloaded",
            "resource-auto-release",
            # Settings > Storage: sounds folder moved, sounds sorted to match, move undone,
            # shrink started / done / cancelled, and Save edits over original (features_now)
            "storage-library-moved", "storage-sorted", "storage-move-undone",
            "storage-shrink-started", "storage-shrink-done", "storage-shrink-cancelled",
            "save-edits-over-original",
            # Board & audio settings (features_now, plus overlap toggle): Overlap, Press
            # again to stop, category auto-switch by app, instant replay, MIDI hotkeys,
            # scoped hotkeys, EQ, ducking, mic gate
            # one song faded into the next; Fade between songs isn't Off (features_now)
            "song-fade", "song-fade-on",
            "overlap-sounds", "press-again-stops", "category-auto-switch", "instant-replay",
            "midi-hotkeys",
            # pads opened by the MIDI helper, once Windows' MIDI service had restarted
            "midi-helper",
            # play by number: on, another key than Alt held (features_now), a sound played,
            # a number no sound has, the goose hidden in its card found; the list of matching
            # sounds on and shown, digits before hotkeys on the same key
            "number-keys", "number-keys-other-hold", "number-keys-played", "number-keys-none",
            "number-goose", "number-list", "number-list-shown", "number-digits-first",
            "number-keys-custom",   # ...a key of your own held
            "scoped-hotkeys", "eq-on", "ducking-on", "mic-gate",
            # Mic card notices: Clownfish Voice Changer on the same mic, an ARM processor,
            # Smart App Control, Windows' Voice Clarity or Audio enhancements off keeping
            # the effect from running
            "mic-clownfish", "mic-arm-pc", "mic-sac-blocked", "mic-voice-clarity", "mic-enh-off",
            # this PC has an ARM processor (features_now), whatever the sounds go through
            "arm-pc",
            # Recently deleted: opened, items restored, items deleted for good
            "deleted-opened", "deleted-restored", "deleted-purged",
            # Pop-out video window opened; Community My submissions opened
            "video-window-opened", "store-submissions-opened",
            # The overlay's editor: opened, the layout changed (once a run), a view added or
            # deleted; a preset made, copied, deleted, given a whole category or rid of one; opened
            # by a gamepad; an added button used (OVERLAY_BUTTONS). Set up (features_now): presets,
            # more views, a layout of its own, hold to show, a hotkey on a gamepad
            "overlay-editor-opened", "overlay-laid-out", "overlay-view-added",
            # ... (once a run each) its window resized, all of it scaled, a number typed; set
            # up (features_now): a window bigger than what's in it
            "overlay-window-sized", "overlay-scaled", "overlay-numbers-typed",
            "overlay-card-size",
            "overlay-has-window",
            "overlay-view-deleted", "overlay-preset-added", "overlay-preset-duplicated",
            "overlay-preset-deleted", "overlay-preset-category",
            "overlay-preset-category-off", "overlay-gamepad",
            # ... a layout copied as a share code, one added from a code, a code that wasn't one
            "overlay-code-shared", "overlay-code-imported", "overlay-code-failed",
            *(f"overlay-do-{k}" for k in OVERLAY_BUTTONS),
            "overlay-has-presets", "overlay-has-views", "overlay-has-layout", "overlay-hold",
            "gamepad-hotkeys",
            # ... its settings that aren't the default (features_now), and any of these or
            # presets, views, a layout or hold to show: customised
            "overlay-colours", "overlay-position", "overlay-monitor", "overlay-size",
            "overlay-opacity", "overlay-hidden-parts", "overlay-keys", "overlay-stays-open",
            "overlay-autohide", "overlay-customised",
            # Edit sound: a part cut out, put back, or deleted from the file (or that
            # failing); Lock / Unlock; History opened, a version put back; a splice named
            "edit-cut-out", "edit-cut-back", "edit-cut-deleted", "edit-cut-delete-failed",
            "edit-locked", "edit-unlocked", "edit-history-opened", "edit-history-restored",
            "edit-splice-named",
            # Combine with another sound: made, failed
            "combine-sounds", "combine-failed",
            # a key set from the Sounds tab's hotkeys button; Clean mic's hotkey pressed
            "hotkey-quick-set", "clean-mic-hotkey",
            # the key that opens the app: pressed, and set at all (features_now)
            "open-app-hotkey", "open-app-hotkey-set",
            # App size picked in Bun's menu
            *(f"window-size-{k}" for k in WINDOW_SIZES),
            # Community: another site picked, one that wouldn't open, the store's own list
            # or a sound's file that didn't come
            *(f"store-site-{k}" for k in STORE_SITES),
            *(f"store-site-failed-{k}" for k in STORE_SITES),
            "store-list-failed", "store-get-failed",
            # the Twitch card: an alert or reward's rule saved, removed or tested, Chat rules
            # saved, Disconnect; the Stream Deck card's Get the plugin
            "twitch-rule-saved", "twitch-rule-removed", "twitch-rule-tested",
            "twitch-chat-rules-saved", "twitch-disconnected", "remote-get-stream-deck",
            "remote-get-taurilanzi",
            # an autoplay's own picture set, or it couldn't be used
            "autoplay-picture", "autoplay-picture-failed",
            # the setup guide's Join the Discord; feedback or a report that didn't send (one
            # that did is never counted: it isn't linked to this PC)
            "setup-discord-join", "message-send-failed")
STEPS = ("added-sound", "played-sound", "sent-to-others",
         # a tab a new user starts without (+ More tabs, Settings > Tabs)
         "added-radio-tab", "added-apps-tab", "added-triggers-tab", "added-pocket-tab",
         "added-autoplay-tab", "added-upnext-tab")
ROUTES = ("cable", "device", "off", "mic")   # library.ROUTES
# the Apps tab's own categories (features/apps/approw.py APP_CATEGORIES + "Other"): any other
# name in Config.apps_categories is one the user made (counted as apps-own-categories)
APPS_BUILT_IN = ("Browsers", "Music & media", "Calls & chat", "Games", "Other")
# the feedback box's "What would you improve?" picks (ui/kit/dialogs/feedbackdialog.py)
IMPROVE = ("sounds", "setup", "voice-chat", "voice-changer", "speed", "looks", "bugs",
           "other")
# the follow-up ticks that open under a pick ("More sounds" > "Memes"), sent as
# improve/<pick>/<name>; only these names
IMPROVE_MORE = {
    "sounds": ("memes", "music", "game", "reactions", "voice-lines"),
    "setup": ("others-hear-me", "pick-mic", "hotkeys", "install"),
    "voice-chat": ("discord", "in-game", "calls", "streaming"),
    "voice-changer": ("more-voices", "more-real", "less-delay", "ai-voices"),
    "speed": ("starts-slow", "heavy", "lags-games", "stutters"),
    "looks": ("crowded", "hard-to-find", "themes", "text-size"),
}
BUGS_MAX = 200   # characters of "What bugs did you hit?" (Fewer bugs opens only that)
LANG_RE = r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,4})?"
TWITCH_LOGIN_RE = r"[a-z0-9_]{1,25}"   # what Twitch allows in a login
DAY_S = 24 * 3600
