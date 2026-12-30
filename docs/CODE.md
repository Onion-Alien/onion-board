# How Onion Board works inside

For people changing the code. Using the app needs none of this: the
[README](../README.md) covers that. The edit → check → build → release loop is in
[DEVELOPING.md](DEVELOPING.md); the rules are in [CONTRIBUTING.md](../.github/CONTRIBUTING.md).

## Sending sounds to others: straight into your mic, the virtual cable, or something else

Setup → Your mic → *How your sounds get in* (also on Settings → Audio, the same card)
picks the route (`Config.route`, `library.ROUTES`):

- **Straight into my mic** (new users start here, `Config.first_start`): Onion Board
  puts a small Windows audio effect on the real mic (`engine/native/directmic/obmic.cpp`, an
  "APO" like Equalizer APO's, built with MinGW by `tools/directmic/build_directmic.py`), so
  Discord and games hear the sounds through the mic they already use. Soundpad works
  the same way. One admin prompt sets it up (`main.py --direct-mic install <endpoint>`,
  `engine/mic/micadmin.py`): the DLL goes to `Program Files\Onion Board
  Mic`, is registered, and takes the mic's stream-effect slot (SFX; Windows runs only
  stream effects in front of each app's recording, after the mic's own endpoint
  effect). An effect the driver had in that slot is saved and run first, inside ours.
  Every value changed is noted under `HKLM\SOFTWARE\OnionBoard\MicPlugin`, before
  anything changes and kind for kind, so `--direct-mic uninstall` (and the
  uninstaller's `--direct-mic remove`) puts the mic back exactly, even after a set-up
  that was killed half-way. If Windows already took the effect off (a driver update,
  "Reset sound settings"), what the driver put there stays and only the notes go. The
  admin step stops Windows' audio for a moment; a helper started first brings it back
  whenever that process ends, killed or not.

  **The mic helper** (`engine/mic/michelper.py`): that first admin step also
  installs `obmichelper.exe` in `Program Files\Onion Board Mic Helper` (the admin part
  above frozen on its own by `tools/buildtools/build_michelper.py`: no Qt, no numpy and none of
  the app modules that can't load without them, ~18 MB,
  with its own copy of `obmic.dll`) and a scheduled task, `\Onion Board\Mic helper`,
  that runs it as SYSTEM. The task has no trigger: it runs only when the app starts it,
  does the job and exits, so nothing stays in the background. Only the accounts that
  set it up (and admins) may start it: every account that went through the prompt
  (`users.txt` in its folder; `S-1-5-21-…` and Entra ID `S-1-12-1-…` accounts). The app
  adds `--for <its SID>` to set-up steps, so a standard user typing an admin's password
  gets it, not the admin; `install_helper` checks it's a real account with a profile
  here. After `schtasks /create` it reads the task back (`verify_task`) and deletes it
  unless it is exactly ours. From then on every admin step the app wants
  (`directmic._elevated`: set-up, repair, another mic, clean-up, removal) goes to the
  helper first, with no prompt: the app writes a one-line request into
  `%ProgramData%\OnionBoard\MicHelper\requests\`, starts the task, and reads the exit
  code from `...\results\` (admins only). The helper runs only the commands in
  `michelper.allowed()`, each with a mic GUID at most, through the same
  `directmic.cli` as the admin copy. It installs only the DLL it carries, so it's used
  for setting up only while its DLL is the app's (`stamp.txt`: `HELPER_VERSION` + the
  DLL's SHA-256); a new effect DLL makes the app ask Windows once more, and that prompt
  updates the helper. A helper older than `MIN_HELPER_VERSION` isn't used at all (raise
  it when the helpers out there have a bug). No helper, or one that doesn't answer:
  Windows' prompt, as before. The Setup tab's mic card fixes a mic Windows took the
  effect off by itself (`MicControl._show_mic_status` / `_auto_fix` in `features/routing/miccontrol.py`): through the
  helper only (`install(..., ask_windows=False)`, never a prompt nobody clicked), once
  per time it's found off; a fix that fails or doesn't hold turns the card into a Try
  again button. `michelper.ready()` keeps its last answer (`known()`, `will_ask()`) so
  the UI thread knows whether Windows will ask and says "click Yes" only then. A clean
  reinstall (`admin_reinstall`) restarts Windows' audio once for the whole job.
  Every step restarts all of Windows' audio (`_audio_off`; restarting only the changed
  mic with `pnputil` left a USB headset's mic without the effect), then checks its work
  (`_after_restart`): the effect's "initialize: endpoint" line in its `apo.log` (or, when
  it can't write that, in Windows' event log; the log takes 40 lines per 10 s, and each mic's
  first start on top, so no line means no start), noted per mic in `MicStarted`, and each mic that opened before the step
  opening again (`appaudio.mic_opens`); one more restart if not, then exit code 8 or 9
  instead of "done". A mic still shut with the effect on it gets the effect off again
  (`_off_shut_mics`: exit code 10 when it opens then). SteelSeries Sonar loses its devices
  in a restart (its mic sends only zeros): `_sonar_keep` / `_sonar_back` read them from
  its local server (`127.0.0.1` only) before and set them again after, so it isn't ended.
  While the helper works on a request it touches
  `results\<id>.ack` every `BEAT_S`: `ask()` keeps waiting while it's fresh (past
  `wait_s`: a prompt now would only hit the lock, code 4), gives up `STALE_S` after it
  stops (killed, crashed) and takes the request back; no `.ack` and no answer, the full
  `wait_s` (helpers before 5). `tools/directmic/sim_directmic.py` kills a helper at every step;
  `tests/engine/test_michelper_task.py` registers a real SYSTEM task on CI's Windows runners.
  `michelper.ready()`/`installed()` run `schtasks`: never on the UI thread (it logs a
  warning if they are). The uninstaller's `--direct-mic remove` runs `remove-all` when
  any piece of a helper is there (`leftover()`): the effect off every mic, then the
  task is deleted and the helper's files go (those in use at the next restart). An admin copy
  whose token has no backup rights (some PCs take them from admins) can't write a mic's
  settings: it sets the helper up first and has it do the step (`micadmin.through_helper`).
  When the admin code changes, bump
  `HELPER_VERSION` (`tests/engine/test_michelper.py` fails until it is).

  Board ↔ effect: `%ProgramData%\OnionBoard\MicPlugin\ring2.bin`, a shared file
  (layout in `directmic.py`'s docstring). The effect publishes the **clean mic**
  (before anything of the board's) and the board takes its mic from there: the meter,
  mic check, OBS voice and voice changer never hear its own sounds come back. For each
  stretch of clean mic the native engine's mic pump mixes the same stretch of what
  others hear and writes it (on the mic's clock: no drift; `DirectMicStream` starts it
  and keeps each sound's place), and in *replace* mode (the
  default) the effect puts that whole send mix, processed voice included, in place of
  the mic about 30 ms later, so every mic feature works as with the cable. Each app
  recording the mic runs its own instance with its own slot in the file. When the
  board is late with a block (a busy PC) the effect fills the gap with the clean mic
  from the moment that block would have been made from (the board publishes a sync
  pair, ring frame -> mic frame, minus its own voice delay), so the voice goes on
  without a skip or a repeat, at the board's mic level (muted stays muted; a changed
  voice goes quiet rather than let the real one out). When it's gone the plain mic
  fades back in. After a hiccup the effect reads a little further behind the board
  (stepping back where it's quiet), and closes that gap again in a quiet moment once
  the board keeps time. A mic at another rate
  than 48 kHz gets the board's mix through a windowed-sinc resampler (no fold-back of
  the highs on 44.1 / 16 kHz mics). Only one board writes the file at a time
  (`board_pid`: a second copy of the app says so instead). Nothing read from the file
  is trusted (anyone signed in can write it); `test_effect_survives_a_fuzzed_ring`
  checks that.
  `directmic.status()` notices a mic Windows took the effect off ('wiped') or one with
  an older copy of it ('outdated'); the Setup tab offers a one-click repair (no prompt
  once the mic helper is there), or the cable. Tests run the real DLL in `testhost.exe`, which loads it the way Windows does.
- **The virtual cable** (the fallback). Settings on the cable route moved to the mic
  route once in 1.9.1 (`Config.mic_first`); a route picked after that stays. While the
  mic isn't set up yet the mic route sends through the cable. Once it is, the cable
  gets nothing: a voice app still set to the cable hears silence, so the card's
  "goes into your mic" is the whole truth. The cable itself is a
  free audio driver (VB-Audio Virtual Cable) that acts like a pipe: the app plays into one end and Discord or the game uses the
  other end as a microphone. It isn't included in this repo because VB-Audio's
  licence doesn't allow redistributing it. `tools\packaging\installer\install-vbcable.ps1` downloads
  the current pack from [vb-audio.com](https://vb-audio.com/Cable/), checks the
  installer is signed by VB-Audio, and runs it. Windows asks for admin permission.
  The app's *Install the free virtual cable* button runs the same script. Other
  virtual cables (VB-Cable A/B, Voicemeeter) are detected too.
- **Another device** (`device`): any output you pick by name (Voicemeeter, a mixer, a capture
  card, a second sound card, an output OBS captures). No cable is needed, the app
  never swaps the cable in or asks to install it, and the send device can't be the
  headphones.
- **Nobody** (`off`): only you hear the sounds, plus the optional stream output.

The route belongs to this PC: backups don't carry it and resetting the audio devices
puts it back to straight into the mic. The rest of this page says "what others hear" for
whichever of these the route picked.

Optional: `winget install Gyan.FFmpeg.Essentials` adds m4a/aac/video support (the
installer runs the same command whenever FFmpeg is missing). The app
finds ffmpeg on `PATH` or in winget's `Links` folder.

## Where things are stored

Settings and imported sounds live in `%APPDATA%\OnionBoard\`. Its `cache\` folder
holds each sound decoded and ready to play (int16 at 48 kHz), so later starts don't
decode anything; it's safe to delete and is rebuilt as needed. The `icons\` folder
there holds the app icon in each theme you've used, which the app's own Desktop and Start
menu shortcuts point at (a reinstall resets them; the next start re-themes them).

## Code layout

Run from source with `tools\run.bat` or `python -m soundboard`. Shortcuts and
PyInstaller use `main.py`. The application lives under `soundboard/` and its audio
engine, with no window code in it, under `engine/`. The separate `addons/` folder at
the repository root contains downloadable add-ons.

### Where a change belongs

- **One tab or workflow** lives in `features/`. The packages are `apps`, `autoplay`,
  `pocket`, `radio`, `settings`, `setup`, `sounds`, `store`, `triggers`, `upnext` and `voice`.
  `effects` supplies their shared audio controls. `downloads` owns the progress
  card and queue. `routing` owns device selection, microphone and output controllers.
- **Shared interface pieces** live in `ui/kit/` and the mascot lives in `ui/bun/`.
  `ui/rail/` owns navigation and status cards. `ui/player/` owns the mixer,
  transport and playback queue. The main window in `ui/window/` creates the
  controllers, including those that live with the feature they serve. Keep lazy
  imports at the point of use so opening the window can leave unused tabs unloaded.
- **The audio engine** is `engine/`, beside `soundboard/`. `playback/` plays and mixes
  and knows the devices, `dsp/` changes sound (its `voicefx/` is the voice changer),
  `capture/` records and listens to programs, `mic/` holds the mic effect, its helper
  and the virtual cable, `native/` is the C++ and `sim/` simulates voice chats for the
  benches. Nothing in it may import Qt, `soundboard.ui` or `soundboard.features`, and
  what it still takes from the rest of the app is a list in
  `tests/tools/test_feature_imports.py` that only gets shorter: hand the engine what it needs
  instead. The user's saved voices and voice setups live in `soundboard/voices/`, speech
  in `soundboard/speech/`.
- **Library services** in `sounds/` manage packs, pad pictures, videos and clips.
  The Sounds tab and its editors live in `features/sounds/`. Network services,
  Tor and downloads live in `online/` (`network/`, `youtube/`, `tools/`, `services/`). Radio owns its directory, player and map.
- **Application services** live in `core/` (`startup/`, `runtime/`, `diagnostics/`,
  `reports/`, `upkeep/`, `userdata/`, `community/`), including startup, asset paths, logs,
  errors, updates, backups and usage reporting. Keep `i18n.py` at package level
  because add-ons import it there. Use `control/` for the local API, MIDI and hotkeys,
  `win/` for Windows helpers and `addons/` for the add-on manager.

For example, `features/autoplay/schedule.py` calculates times without Qt.
`model.py` reads and writes settings, `runner.py` coordinates playback and timers,
and `tab.py` builds the controls. Put reusable widgets in the kit so they can be
imported without importing a tab. `tests/tools/test_feature_imports.py` checks the shared
widgets and the engine, and detects cycles between feature packages.

Group related files under a feature when they form a workflow, such as
`features/sounds/editor/`. Keep the tab entry point and coordination at the
feature root. Shared UI code follows the same convention under `ui/kit/`.
Before adding another level, check the diagnostic path rules in
`core/reports/usagetrace.py`. The coverage test in `tests/core/test_usage.py` verifies that
problem reports can identify each source file without including its parent path.

### Package index

**Feature packages**

[Apps](#apps) · [Autoplay](#autoplay) · [Downloads](#downloads) · [Effects](#effects) · [Pocket](#pocket) · [Radio](#radio) · [Routing](#routing) · [Settings](#settings) · [Setup](#setup) · [Sounds](#sounds) · [Store](#store) · [Triggers](#triggers) · [Up next](#up-next) · [Voice](#voice)

**Interface**

[Main window](#main-window) · [Navigation rail](#navigation-rail) · [Player and queue](#player-and-queue) · [Shared widgets](#shared-widgets) · [Mascot](#mascot)

**Services and tools**

[Audio engine](#audio-engine) · [Microphone integration](#microphone-integration) · [Voice processing](#voice-processing) · [Saved voices](#saved-voices) · [Speech and training](#speech-and-training) · [Sound library](#sound-library) · [Network services](#network-services) · [Hotkeys and remote control](#hotkeys-and-remote-control) · [Application services](#application-services) · [Entry point and translations](#entry-point-and-translations) · [Add-on manager](#add-on-manager) · [Windows integration](#windows-integration) · [Theme data](#theme-data) · [Other soundboards](#other-soundboards) · [Voice chat simulation](#voice-chat-simulation) · [Build and repository files](#build-and-repository-files)

### Apps

| file | what it does |
|---|---|
| `soundboard/features/apps/replay.py` | instant replay: process loopback of everything but Onion Board into a ring buffer, saved as a pad on its hotkey |
| `soundboard/features/apps/appspanel.py` | the Apps tab: one card per program (level, **Send**, call/stream output, volume, *Hear it myself*, and its *Clip editor*); recordings and editor saves go to Saved clips first, and Add to Sounds creates a pad; programs are remembered by .exe and folder |
| `soundboard/features/apps/approw.py` | the Apps tab's cards (`AppRow`), their category headings and `AppGrid`, the program lister off the UI thread, and the .exe / folder keys programs are remembered by |
| `soundboard/features/apps/approwparts.py` | part of an Apps card (`AppRow`): fitting it to its width, where it sends, and showing the program's state, status, sending, recording and icon |
| `soundboard/features/apps/applister.py` | the program lister off the UI thread (`_Lister`) and the .exe / folder keys and saved volume (`approw` re-exports them) |
| `soundboard/features/apps/appcapture.py` | the Apps tab's capture, Record and clip editor half (`AppsTab.capctl`): one capture per card while it's sent, recorded or its clip editor listens; saving to Saved clips |
| `soundboard/features/apps/windowview.py` | the Apps tab's eye button: a small live picture of a program's window under its card (a worker grabs about 4 a second, only while open, on screen and the app is in front) |
| `soundboard/features/apps/clipeditor.py` | the Apps tab's clip editor, folded away under each card until opened: the live waveform of the program's last minute, drag to select, preview in headphones, Save to clips, the Edit menu and its keys |
| `soundboard/features/apps/clipshelf.py` | the Apps tab's *Saved clips* and the Voice tab's *Recordings* (one widget): rows painted by `ClipRowDelegate` (round play button, name, where · when, waveform that fills as it plays, Live pill, length), one set of row buttons (through mic, add to Sounds, more) that follows the hovered or picked row; search, app/day groups, batched rows, background inactivity cleanup and waveform drawing; Space / double-click plays, Enter sends, Esc stops, F2 renames, Del deletes (Undo bar) |
| `soundboard/features/apps/clipsaving.py` | keeping a recording, an edit or your voice as a saved clip, on `slowsave`'s worker |
| `soundboard/features/apps/cliprows.py` | how the clips list draws its rows: the row sizes, `ClipRowDelegate`, the length and date text and the resize handle (`clipshelf` re-exports them) |
| `soundboard/features/apps/clipshelfactions.py` | part of `ClipShelf`: playing, sending, renaming, adding, copying and deleting clips, their menu, and the clean-up with its undo |

### Autoplay

| file | what it does |
|---|---|
| `soundboard/features/autoplay/model.py` | Autoplay settings, presets, sound selection and saved data |
| `soundboard/features/autoplay/schedule.py` | Clock parsing, next scheduled time and allowed hours |
| `soundboard/features/autoplay/runner.py` | Timer, events, playback and stop rules for running autoplays |
| `soundboard/features/autoplay/coming.py` | the list of an autoplay's next sounds (Up next's pop-up), opened from its card or its chip |
| `soundboard/features/autoplay/picture.py` | An autoplay's own picture: the tile on its card, its menu (a file, a link, remove) and the files it's kept in |
| `soundboard/features/autoplay/soundpick.py` | Autoplay sound and category picker dialogs |
| `soundboard/features/autoplay/card.py` | one autoplay's card: it opens in place with When, What and Rules, shows the countdown, and has Start / Stop and its menu |
| `soundboard/features/autoplay/parts.py` | the small widgets the cards are built from: number and time boxes, chips, the lines they sit on |
| `soundboard/features/autoplay/presettiles.py` | the preset tiles on an empty Autoplay tab |
| `soundboard/features/autoplay/tab.py` | the Autoplay tab: its bar, its list of cards, adding, duplicating and deleting one, and the chip by the player bar |
| `soundboard/features/autoplay/wording.py` | the words it shows: presets, choices, an autoplay's pace and what it's doing now |

### Downloads

| file | what it does |
|---|---|
| `soundboard/features/downloads/downloadbar.py` | persistent top download bar across tabs and in mini player mode: parsing, download progress with live percentage, processing stages, queue badge, and cancel button |
| `soundboard/features/downloads/downloadlook.py` | part of `DownloadBar`: its look in the theme (style sheet, the card's own colours, painted so they change smoothly) and lining up its first line of text |
| `soundboard/features/downloads/downloadmotion.py` | how the download card moves: rising in and sinking away (`Ghost`), its rows gliding to their new places (`RowFilm`), the list closing as it folds (`Veil`), and when it stands still (`moves`: lite mode) |
| `soundboard/features/downloads/downloadplace.py` | part of `DownloadBar`: where it sits (banner or corner card above the player bar), folding to its pill and gliding between them |
| `soundboard/features/downloads/downloadrows.py` | part of `DownloadBar`: the list of picks waiting, up next, added and failed, and retrying a failed one |
| `soundboard/features/downloads/downloadbits.py` | the download card's sizes and timings and its clickable queue row and summary line (`downloadbar` re-exports them) |
| `soundboard/features/downloads/downloadparts.py` | the download card's parts: the progress line and its colours in every theme, the kind tag, the tick / cross flash when a pick ends, a pick's title and source in words, the pictures' rounded corners, the accent glow's strength |

### Effects

| file | what it does |
|---|---|
| `soundboard/features/effects/speedpitch.py` | Live controls: speed, pitch and effects for Sounds (folded in under the pads), and pitch and effects pop-ups for Radio and Apps; the speed gauge turns red at 8x |
| `soundboard/features/effects/presettile.py` | a built-in effect preset as a picture tile (Sounds tab's Live controls) |
| `soundboard/features/effects/soundpanel.py` | Live controls' speed, pitch, volume and effect knobs with their typed values, quick buttons and presets: one set of widgets for the Live controls pop-up and Edit sound |
| `soundboard/features/effects/effectrow.py` | one effect's card in the voice changer (`EffectRow`) and which Edit voice tab it's on; `on_top`: an effect that isn't part of the voice |
| `soundboard/features/effects/fxcontrols.py` | the voice changer's small controls: `Switch` and `ParamSlider` (an effect setting's slider with its name and value) |
| `soundboard/features/effects/mypresets.py` | your own presets: Live controls' (speed, pitch, effects, volume) and Edit sound's (a sound's effects) under a name, in `%APPDATA%\OnionBoard\my-presets.json` |

### Pocket

| file | what it does |
|---|---|
| `soundboard/features/pocket/pockettab.py` | the Pocket tab (`MainWindow.pocket`, off for new users): *Get Onion Pocket* while it isn't installed; once it is, the add-on's own card and an *Add-on* card (its version, check for updates / update, report a problem, remove) |
| `soundboard/features/pocket/divebun.py` | the Pocket tab's picture: Bun in diving gear in a small underwater scene, plugging the phone's cable into the PC's and giving a thumbs-up; painted with QPainter, rests on the thumbs-up after 30 s, still in Lite mode |

### Radio

| file | what it does |
|---|---|
| `soundboard/features/radio/radio.py` | Radio tab back end, its names in one place (`radio.RadioPlayer`, `radio.Station`, ...): the code is in the four modules below; setting a name here sets it where that code reads it |
| `soundboard/features/radio/radiostation.py` | Radio Browser's addresses, a station (`Station`) and which stream may be played from it, searching text, reading the directory's answers gently, what to say when it can't be reached |
| `soundboard/features/radio/mapdata.py` | the map's data: its land outlines (shipped, SHA-384-checked) and country labels, each station's dot, the town names |
| `soundboard/features/radio/radiodir.py` | the Radio Browser directory client (`RadioDirectory`): stations for the map (a day's cache), search, the click a station start sends; the bitrate cap and patience from Settings > Data & quality |
| `soundboard/features/radio/radioplayer.py` | the stream player (`RadioPlayer`): Qt Multimedia decodes, a `QAudioBufferOutput` hands 48 kHz PCM to the engine, dropped streams are reopened; the decoder's DLLs preload on a thread when the tab first opens |
| `soundboard/features/radio/radiodead.py` | stations whose server turns the listener away: after one won't play its server (and the other stations on it) is asked once; the refused ones stay off the map, Popular and searches for a day (`dead.json`) |
| `soundboard/features/radio/radiopanel.py` | the Radio tab: search bar, the map (click a dot to play), station list, favourites, Send / record / last 15 s, the now-playing strip |
| `soundboard/features/radio/radiomap.py` | part of `RadioTab`: the flat map, its dots and town labels, picking a station on it, the popular and remembered stations, and the directory being down |
| `soundboard/features/radio/radiosearch.py` | part of `RadioTab`: searching as you type, the matches already known, and the phone remote's station lists |
| `soundboard/features/radio/radioinfo.py` | part of `RadioTab`: the info line, the now-playing title and buttons, favourites, the Live switch, fitting a narrow window, volume, hearing and recording |
| `soundboard/features/radio/radiobits.py` | the Radio tab's timings and list sizes and its steady-width button text (`radiopanel` re-exports them) |
| `soundboard/features/radio/radiolist.py` | the Radio tab's station list (`RadioTab.listctl`): Popular / Favorites / Recent, the genre chips, country / quality / sort filters and the painted station rows |
| `soundboard/features/radio/flatmap.py` | the Radio tab's world map, painted by Qt (no web engine): dots, town names, zoom and drag; it re-exports the names of the pieces below |
| `soundboard/features/radio/mapparts.py` | the Radio map's small parts: Bun's loading card, colour fills, the stations' dot sizes and glow, moving dots that would cover each other apart |
| `soundboard/features/radio/maptiles.py` | `MapTiles`, a mixin of `FlatMap`: the world drawn in tiles once per zoom, a slice at a time, with the last whole view stretched in for them meanwhile |
| `soundboard/features/radio/maplabels.py` | `MapLabels`, a mixin of `FlatMap`: where the country names go at each zoom, drawn over the stations |

### Routing

| file | what it does |
|---|---|
| `soundboard/features/routing/miccontrol.py` | straight into the mic and the virtual cable in the main window (`MainWindow.micctl`): the mic effect's status, putting it on the mic (and back by itself), the mic helper, its update offer, falling back to the cable; installing, removing and fixing the cable; Windows' mic settings |
| `soundboard/features/routing/routecontrol.py` | where the main window's sounds go (`MainWindow.routectl`): the device pickers, the route (the mic, a cable, or only you), the extra send outputs and OBS's device, what the mic button and mute do |
| `soundboard/features/routing/devicecontrol.py` | the audio devices of the main window (`MainWindow.devctl`): opening them on a worker one job at a time, re-scans, the latency, following Windows' default output, getting a lost device back |

### Settings

| file | what it does |
|---|---|
| `soundboard/features/settings/settingscontrol.py` | the Settings page of the main window (`MainWindow.setctl`): opening it on a page in the window's place, growing the mini player for it, closing and keeping it, building it (and a spare Edit sound) ahead of time |
| `soundboard/features/settings/twitchcard.py` | Settings → Remote's *Twitch* card: connect (the code), the rewards' and alerts' rows, chat commands on / off, disconnect, the guide and AI prompt buttons |
| `soundboard/features/settings/twitchrules.py` | The Twitch card's rules: a row per channel point reward and alert (what it plays, *Test*, *More options*), the dialog for a line to say and from how many bits, and the *Chat rules* dialog |
| `soundboard/features/settings/twitchguide.py` | The Twitch card's *Twitch guide* (step by step) and *Copy AI prompt* (the card, the rewards and alerts set now, the chat rules, the sounds, and the control API calls for the extras) |
| `soundboard/features/settings/remoteaccess.py` | remote control in the main window (`MainWindow.remctl`): the control API started / stopped to match the settings, and the phone-remote add-ons (Onion Pocket): starting, updating in place, removing, stopping them at quit |
| `soundboard/features/settings/remotehost.py` | Onion Board as the host of a "remote" add-on such as Onion Pocket: its settings (never in a backup), a lan server offering a list of actions, and the look of its card (on the Pocket tab) |
| `soundboard/features/settings/netactivity.py` | the *Network activity* view: Simple (one row per server) and Detailed (one row per connection, with everything about the picked one), Copy and Clear |
| `soundboard/features/settings/countdialog.py` | *What Count me in sends*: the table behind the eye button by Settings' *Count me in* (keep it in step with `usage.py` and SECURITY.md) |
| `soundboard/features/settings/settings.py` | Settings (a page inside the main window: `MainWindow.open_settings`): the dialog, its search and its card helpers; the pages are in `features/settings/` (`HOTKEY_ACTIONS`, `HotkeyDialog` and `pretty_key` still import from here, for older code) |
| `soundboard/features/settings/` | Settings' pages, one module each (`help.py`: Add-ons and About, `audio.py`, `appearance.py`, `keys.py`: Hotkeys and Overlay (with the hotkey capture dialog), `general.py`, `connection.py`: Connection and Updates, `privacy.py`: Privacy, Data and Offline mode, `storage.py`: Storage (the library's size, space limit, Sound quality, copy-or-link and Shrink sounds I already have), `addons.py`: Add-ons and Remote, `heading.py`: the heading row, `pagelayout.py`: cards side by side, folded explanations and the Sections menu). Each is a QObject the dialog owns (`SettingsDialog.<page>`, `Page` in `__init__.py`); the widgets they build stay on the dialog (declared on `Built`, which it inherits) |
| `soundboard/features/settings/goose.py` | the hidden goose: the ⓘ of *Play by number* clicked 5 times fast sends it across the card (drawn in code, no picture file) |
| `soundboard/features/settings/resetguide.py` | the Reset guide (pick → check → reset and restart) and the Restore points window |

### Setup

#### Setup page and app integration

| file | what it does |
|---|---|
| `soundboard/features/setup/appsetup.py` | the *Looks like you're using Discord. Set up for it?* bar: when a voice chat app or a game starts listening, offers the simple mode that suits it once, then switches by itself the next time (with Undo) |
| `soundboard/features/setup/appsetupcontrol.py` | set up for the app you're using, in the main window (`MainWindow.appsetctl`): noticing the voice app or game in front, the bar offering to set up for it (Yes / Not now / x, Undo), its checks once done, picking where sounds go by itself |
| `soundboard/features/setup/cardhome.py` | one card in two places: Setup's Your mic card (`MainWindow.how_home`) moves to the top of Settings → Audio when that page shows, and home when Setup shows (not on every close: each move restyles the card) |
| `soundboard/features/setup/discordcfg.py` | Discord's own voice settings, read from its files (its LevelDB web storage, read only): which ones are wiping out sounds |
| `soundboard/features/setup/discordcard.py` | Discord's card on the Setup tab (`MainWindow.discord_card`), beside Your mic: the Discord mode switch (Discord's filters off or back on, read from its files), Headphones or speakers and Turn Discord mode off when I close Onion Board |
| `soundboard/features/setup/discordnotify.py` | Short-lived tray notification shown by the Discord restore helper |
| `soundboard/features/setup/discordtalk.py` | puts Discord's voice clean-up back the way you talk when the board closes: one record appended to its LevelDB log, only while Discord is closed (else the `--discord-restore` helper waits for it to close), after a backup |
| `soundboard/features/setup/pocketcard.py` | Onion Pocket's card on the Setup tab (`MainWindow.pocket_card`), only while it's installed: on the left in Set up your voice apps's place (that moves right); shut it says if phones can reach the board, its fold opens the add-on's own controls |
| `soundboard/features/setup/setupbuild.py` | building the Setup page: its cards and the step-by-step guide (`SetupPageBuild`, a mixin `WindowBuilder` inherits) |
| `soundboard/features/setup/setupshow.py` | Bun building your mic on the Setup tab while Onion Board goes onto it (Windows asking, then loading) |

#### First-run wizard, steps and shared navigation

| file | what it does |
|---|---|
| `soundboard/features/setup/wizard/cablestep.py` | the guide's *where your sounds go* step: the mic effect, the virtual cable's installer (and the restart it may need, `resume_after_restart`) or another way out; *Switch to the virtual cable?* |
| `soundboard/features/setup/wizard/devicestep.py` | the guide's speakers and mic step: device tiles, the live level and the test sound |
| `soundboard/features/setup/wizard/communitystep.py` | the first launch's last page: "Join us on Discord" |
| `soundboard/features/setup/wizard/discordstep.py` | the guide's last step: what to pick in Discord (or a game, Steam, OBS), read back from Discord's own settings on a kept thread |
| `soundboard/features/setup/wizard/librarystep.py` | the guide's *Your sound library* step: three choices with Bun (Best quality, Balanced, Save space: `quality.LIBRARY_PRESETS`) and *Choose myself* with the Sound quality, copy-or-link from the PC and the space limit |
| `soundboard/features/setup/wizard/lookstep.py` | the guide's first-launch steps (*Make it yours*): the tabs to start with, a language, a look, the privacy switches and *Set up Discord for me* |
| `soundboard/features/setup/wizard/mictest.py` | the quick setup's mic test, its last result (pass / fail, when) under HKCU\Software\OnionBoard: the uninstaller's feedback form reads it |
| `soundboard/features/setup/wizard/setupbackdrop.py` | the first launch's plain backdrop behind the guide: the loading screen hands over to its logo, which glides to the corner, and it fades to the app when the guide closes |
| `soundboard/features/setup/wizard/setupwizard.py` | the first-run guide with Bun (mic, headphones, where your sounds go: straight into your mic, or the cable or another way out, then Discord; on the first launch, then a language and a look): its frame (the steps, Back / Next, the motion); each step's page is a mixin below |
| `soundboard/features/setup/wizard/testtune.py` | the guide's test sound: a short 8-bit fanfare made in numpy |
| `soundboard/features/setup/wizard/wizardkit.py` | the guide's shared sizes (tiles, margins, gaps, Bun's size) and small builders (`_header`, `_label`, `_card`) the steps and the chat guides use |
| `soundboard/features/setup/wizard/wizardparts.py` | the guide's own widgets: the step bar, the page stack that fades between steps, its scroll area and the cable step's status card |

#### Voice app guides and release highlights

| file | what it does |
|---|---|
| `soundboard/features/setup/guides/chatguide.py` | the Discord and game voice-chat guides (the settings that keep sounds clean) and the check that runs from them |
| `soundboard/features/setup/guides/steamguide.py` | the Steam voice chat help (where Steam picks the mic, its noise cancellation) |
| `soundboard/features/setup/guides/streamguide.py` | the streamer guide for remote control (Stream Deck keys, channel points, chat commands, with the links to copy) and the prompt that lets an AI assistant set it up |
| `soundboard/features/setup/guides/whatsnew.py` | the *What's new* window shown once after an update, with what the release added, a button to the settings it's about and a link to the Discord (`NOTES`, newest first: add one per release) |

#### Audio destinations, device recovery and microphone guidance

| file | what it does |
|---|---|
| `soundboard/features/setup/devices/alsosend.py` | Setup → Speakers and headphones → *Also play on* (`cfg.also_send`): a row per extra output with a − button, and **+ Add a device**; each gets a copy of what others hear (`Engine.set_copy_devices`, one `enginenative.NativeCopy` lane each). Also built into Settings → Audio |
| `soundboard/features/setup/devices/audiorecovery.py` | Settings audio recovery card, confirmation dialogs and background mic-effect repair, clean reinstall and removal |
| `soundboard/features/setup/devices/cableconfirm.py` | the are-you-sure box before the virtual cable: what it means (CABLE Output in every app), and the mic as its main button |
| `soundboard/features/setup/devices/destpanel.py` | the mode picker and the custom-modes editor |
| `soundboard/features/setup/devices/miclater.py` | *Your sounds aren't in your mic yet*: shown after a guide finished without the mic effect |
| `soundboard/features/setup/devices/micnotes.py` | Clean mic advice for setup, alerts and status messages when noise removal is available |
| `soundboard/features/setup/devices/micupdate.py` | Windows' admin shield on the buttons that ask for permission |
| `soundboard/features/setup/devices/virtualmicbox.py` | the box when the picked mic is another app's virtual one: names the app, and use the real mic / try again / try anyway / the cable |

### Sounds

#### Sounds tab and playback sources

| file | what it does |
|---|---|
| `soundboard/features/sounds/linkbar.py` | the Sounds tab's link bar: a link pasted into *Search sounds* is looked up with yt-dlp, then added as a sound or played once |
| `soundboard/features/sounds/livedock.py` | the Sounds tab's Live controls: their pill and Now playing's on the player card's top line (side by side, or stacked when narrow), and the panel they open in over the pads |
| `soundboard/features/sounds/soundsbuild.py` | building the Sounds page: its toolbar, the search box, the pads and the bars around them (`SoundsPageBuild`, a mixin `WindowBuilder` inherits) |
| `soundboard/features/sounds/soundscontrol.py` | the board's sounds coming in (`MainWindow.soundctl`): loading them all on a worker, each one's audio arriving, a clip, recording or download made into a sound, moving and renaming a pad |
| `soundboard/features/sounds/sourcecontrol.py` | Details → *Delete info* (`MainWindow.srcctl`): takes where a sound came from out of its file's tags on a worker, and puts the info back with a message when the file can't be changed |
| `soundboard/features/sounds/sourcedialog.py` | the pad menu's *Details* for a downloaded sound: its picture, title, channel and dates, with *Open on YouTube*, *Copy link* and *Delete info* |
| `soundboard/features/sounds/videowindow.py` | the player's *Video* window: a video pad's picture, following the pad's own audio (play, pause, seek, speed) |

#### Sound editing, previews, effects and splices

| file | what it does |
|---|---|
| `soundboard/features/sounds/editor/combinedialog.py` | the *Combine sounds* window (a pad's menu): which sounds, their order, the new one's name |
| `soundboard/features/sounds/editor/dialogs.py` | per-sound Edit dialog: the Sound tab (name, volume, hotkey, fades…) and the Effects tab |
| `soundboard/features/sounds/editor/editadvanced.py` | Edit sound's Advanced view: the pad's picture, name and hotkey on top, the waveform pinned under them (zoom, ruler, fades, splices), then one section at a time (Speed & loudness, Fades, Effects, Equalizer, Splices) from tabs (a picker when narrow), only the effects that are on plus the Add effect picker, the Simple / Advanced switch |
| `soundboard/features/sounds/editor/editcontrol.py` | the Edit sound windows of the main window (`MainWindow.editctl`): one per sound plus a spare kept built, saving or saving a copy when one closes, closing them when their sound goes, Duplicate, Open file location, rendering a sound again |
| `soundboard/features/sounds/editor/editdialogparts.py` | part of the Edit dialog: its Source line, the fade cells, the render and live-preview progress, the picture, the pad colour, the name check and the hotkey |
| `soundboard/features/sounds/editor/editplayer.py` | the player in Edit sound: the board's player bar again (play / pause, stop, skip, name and seek line, time, Sounds for others, Hear it myself), the Now playing chips and Stop all; the board's player sets it as it sets its own |
| `soundboard/features/sounds/editor/editsummary.py` | the top of Edit sound's Simple view: the sound's length and a chip with an × for everything on it |
| `soundboard/features/sounds/editor/effectspanel.py` | shared waveform, trim, effects and presets for both edit views |
| `soundboard/features/sounds/editor/splicepanel.py` | Edit sound Advanced's splices: the Splices section and context menu (each splice's name, times, play, remove, Combine splices) |
| `soundboard/features/sounds/editor/historydialog.py` | Edit sound's History: every saved change to the sound in words, newest first, and Restore, which loads one into the editor as a draft |
| `soundboard/features/sounds/editor/trim.py` | the Effects tab's trim control: the waveform with exact-time boxes, Keep all, and the buttons that make, cut out and join splices |
| `soundboard/features/sounds/editor/voicepicker.py` | Edit sound → Effects → Voice: picture cards of the voice changer's voices, the AI voices and your setups, to lay a voice over a sound |
| `soundboard/features/sounds/editor/waveform.py` | the waveform in the trim control: start / end handles; big in the Advanced view (time ruler that seeks, zoom, fades drawn, the volume line, splices: parts created from a dragged selection, numbered) |

#### Recordings, backups and sound pack imports

| file | what it does |
|---|---|
| `soundboard/features/sounds/imports/importbackup.py` | backups in the main window (a mixin of `ImportControl`): exporting the board, a category or some sounds, importing a backup with its settings and hotkeys |
| `soundboard/features/sounds/imports/importcontrol.py` | getting sounds in, in the main window (`MainWindow.impctl`): Add sounds / folder / link, dropped files, the sounds folder's loose files, other soundboards; its backups and sound packs are the mixins below |
| `soundboard/features/sounds/imports/importpacks.py` | sound packs in the main window (a mixin of `ImportControl`): the Free packs page in the tabs' place, a pack's category, tidying, resetting and removing a pack |
| `soundboard/features/sounds/imports/importreport.py` | what an import skipped and why, sorted into plain groups: the toast's summary line and the *See why* list you can copy |
| `soundboard/features/sounds/imports/packcards.py` | one free pack on that page: its card, the words on its Add / Remove button, and its *Preview* window with a few of its sounds as pads |
| `soundboard/features/sounds/tempdrop.py` | deleting the downloads' temp folders on a worker, never on the window's thread |
| `soundboard/features/sounds/imports/packdownloads.py` | the free packs being downloaded, for the whole app: they go on with the page closed, and their sounds go on the board as they come |
| `soundboard/features/sounds/imports/packsdialog.py` | the *Free sound packs* page (Sounds tab → Backup, in the tabs' place): search, filter chips and a grid of packs to add, their previews preloaded, and where to share your own |
| `soundboard/features/sounds/imports/recordmic.py` | the Sounds tab's *Record a sound* window: a mic take (`Engine.start_mic_take`) or what's playing (`Engine.start_play_take`: sounds + radio, no mic), spooled by `recorder.MicTake`, raw or through the voice changer, trimmed and added as a pad; not modal |

#### Library organization, search, caching and pad actions

| file | what it does |
|---|---|
| `soundboard/features/sounds/library/cachecontrol.py` | long sounds' renders in the cache (`MainWindow.cachectl`): a long sound a stream can't play (played backwards, an AI voice, ...) asleep until pressed, the least lately played renders packed away past `cachelimit.CAP_BYTES`, Release RAM |
| `soundboard/features/sounds/library/categorycontrol.py` | categories in the main window (`MainWindow.catctl`): the category tabs and sub-category row, picking, adding, renaming, deleting and colouring them, a sound's categories, switching category while a chosen program is in front |
| `soundboard/features/sounds/library/categorytabs.py` | the row of category tabs (the wheel moves it, a pad can be dropped on one) and the sub-category chips under it |
| `soundboard/features/sounds/library/deleteall.py` | the two "are you sure?" steps of the All tab's Delete all sounds |
| `soundboard/features/sounds/library/libraryfull.py` | the *Your library is full* pop-up: a sound just added (download, import, recording) took the library past its space limit; it's kept, and the pop-up offers a small MP3, linking to the PC's file instead, or a higher limit |
| `soundboard/features/sounds/library/lockcontrol.py` | sounds whose own file is being written, replaced or moved (`MainWindow.lockctl`): none plays or opens in Edit sound until that's done, and its pad says *saving…* |
| `soundboard/features/sounds/library/movecontrol.py` | moving the sounds' files, in the main window (`MainWindow.movectl`): starts the moves Settings > Storage asks for, carries on with unfinished ones at the start, keeps the sounds and settings in step, and the Moves window (a bar and a table of every move with Cancel or Undo) |
| `soundboard/features/sounds/library/newsounds.py` | new sounds marked like unread mail: a glow on each new card until the mouse goes over it or you leave Sounds, and a count ("3 new", with an arrow while more are coming in) on the Sounds tab while you are elsewhere |
| `soundboard/features/sounds/library/padbatch.py` | picking several pads (Ctrl / Shift+click, Ctrl+A) and changing them together: delete with one Undo, colour, volume, fades, categories |
| `soundboard/features/sounds/library/padcontrol.py` | a pad's own controls in the main window (`MainWindow.padctl`): its right-click menu, volume slider and nudges, its picture, and the View menu (sort, grid or list, row size, pad size) |
| `soundboard/features/sounds/library/removecontrol.py` | taking sounds off the board (`MainWindow.rmctl`): asking first, removing one or several, the Undo bar, the Recently deleted bin and restoring from it |
| `soundboard/features/sounds/library/searchcontrol.py` | the Sounds tab's search box (`MainWindow.searchctl`): filtering the pads as you type, a link pasted in it, searching YouTube and other sites from it |
| `soundboard/features/sounds/library/shrinkrun.py` | a `sounds.shrink` run for the window: progress and the end as Qt signals, and sounds pointed at a renamed file on the UI thread (settings saved) before the old file goes |

#### YouTube search and result cards

| file | what it does |
|---|---|
| `soundboard/features/sounds/youtube/ytcard.py` | one web search hit's card (`ResultRow`): the thumbnail (`Thumb`, with the download's progress and the player's equalizer over it), title, channel, counts, *Play* / *Add* |
| `soundboard/features/sounds/youtube/ytlabels.py` | words on the web search's cards: view / like counts and `ClampLabel` (a label cut to a few lines with an ellipsis; the Store's cards use it too) |
| `soundboard/features/sounds/youtube/ytsearch.py` | the Sounds tab's web search: Enter in *Search sounds* shows YouTube or SoundCloud hits as a grid of cards (thumbnail, title, length) in place of the pads; *Play* / *Add* hand one to the link bar; the one in the player shows a bouncing equalizer and *Play* becomes *Pause*; it re-exports the cards' names below |
| `soundboard/features/sounds/youtube/ytwaiting.py` | the web search's loading view (`SearchingView`: Bun or Hoot over a sliding bar) and its *Back* button (`BackHome`) |

#### In-game overlay, placement and settings

| file | what it does |
|---|---|
| `soundboard/features/sounds/overlays/overlay.py` | the in-game overlay: a panel of pads that never takes focus, driven by number keys or clicks, on a chosen monitor and spot (or wherever it was dragged) |
| `soundboard/features/sounds/overlays/overlaysettings.py` | the overlay's settings and where it goes: its keys, modes and positions, picking the monitor and placing it (`overlay` re-exports them) |
| `soundboard/features/sounds/overlays/overlaywindow.py` | the overlay's window: clicks, dragging, fading, following the game's monitor |
| `soundboard/features/sounds/overlays/overlayface.py` | the overlay's picture, for its window and for Settings': where each part goes with some hidden, painting in cached layers |
| `soundboard/features/sounds/overlays/overlaylayout.py` | a layout made by hand: where each piece goes, the buttons that can be added, and the lines pieces snap to |
| `soundboard/features/sounds/overlays/overlaycanvas.py` | the editor's Layout tab: the overlay up close, to move and resize its pieces |
| `soundboard/features/sounds/overlays/overlaypieces.py` | the list beside it: every piece, to add or take off |
| `soundboard/features/sounds/overlays/overlaycamp.py` | the picture behind it on the Position tab: Bun, Hoot and the Onion Alien camping at night |
| `soundboard/features/sounds/overlays/overlaystage.py` | the editor's Position tab: the overlay on a picture of your monitor, to drag to its spot |
| `soundboard/features/sounds/overlays/overlayeditor.py` | the overlay editor, a page beside the tab rail with its heading where Settings has its own: its Layout, Sounds and Position tabs, and the views with their hotkeys |
| `soundboard/features/sounds/overlays/overlayshare.py` | sharing a layout: its share code (`OBL1-…`), the store's list of them, and one taken as a new view |
| `soundboard/features/sounds/overlays/overlaynumbers.py` | the boxes over that list: X, Y, width and height of the piece picked, or the whole overlay's size |
| `soundboard/features/sounds/overlays/overlaypicture.py` | a small picture of the overlay in some look, for a shared layout's card and the window that shares one |
| `soundboard/features/sounds/overlays/overlaystore.py` | the Store tab's *Overlays*: a card with its picture per shared layout, taking one, and the *Share a layout* window |
| `soundboard/features/sounds/overlays/viewkeys.py` | Settings → Overlay → Hotkeys: a row for each more view, and *New view*; and → Gamepad: a row for each with its button |
| `soundboard/features/sounds/overlays/overlaypad.py` | the overlay driven with a gamepad: the outline, where each direction goes, play and close, a tile's own button; and when Settings shows its gamepad parts (`PadWatch`) |
| `soundboard/features/sounds/overlays/overlaylook.py` | the overlay's colours: the theme's or picked ones (a preset's own, or the whole overlay's), with words that read on them |
| `soundboard/features/sounds/overlays/overlaymenu.py` | the Sounds tab's overlay icon's menu: open it, its editor, the Overlay builder, switch preset |
| `soundboard/features/sounds/overlays/presetparts.py` | the Overlay builder's starter grids for a new preset, and its Appearance panel (size, opacity, colours) |
| `soundboard/features/sounds/overlays/presetedit.py` | Settings → Overlay → Overlay builder, and the editor's Sounds tab: making, filling, swapping and switching the overlay's own sets of nine sounds, and the one-sound picker |

### Store

| file | what it does |
|---|---|
| `soundboard/features/store/storetab.py` | the *Store* tab: free CC0 sounds to hear, add, vote on or report; it re-exports the names of the pieces below |
| `soundboard/features/store/storerow.py` | one sound on the *Store* tab (`SoundRow`): a card with *Play*, its name, where it's from, the votes, *Play next*, *Add* and *Report* (a voice's card with its picture is laid out here too) |
| `soundboard/features/store/storeinfo.py` | a sound card's source and age (`InfoLabel`), with category, kind and duration in the tooltip |
| `soundboard/features/store/members.py` | recent member sounds and private submission history |
| `soundboard/features/store/storeshare.py` | the *Store* tab's *Share a sound* window (`ShareDialog`): a file or a link, then a thank-you |
| `soundboard/features/store/storefit.py` | `StoreFit`, a mixin of `StoreTab`: the toolbar on one row or two, as many sound or voice cards per row as fit the tab's width |
| `soundboard/features/store/storeplay.py` | `StorePlay`, a mixin of `StoreTab`: *Play* / *Stop* / *Play next*, hearing a sound first in your headphones, a shared link's card following the player |
| `soundboard/features/store/storelook.py` | the *Store* tab's pictures: a sound's emoji tile (from its name, tags and category; bars bounce while it plays), the banner with Bun |
| `soundboard/features/store/storevoices.py` | the Store tab's *Voices*: a row per community voice and the *Share a voice* window |

### Triggers

| file | what it does |
|---|---|
| `soundboard/features/triggers/logoduel.py` | a silent laser exchange between the Board and Watch logos when clicked on the Triggers tab |
| `soundboard/features/triggers/triggerstab.py` | the Triggers tab: Hoot (`style/owl.py`) and *Add Onion Watch to this tab* until the add-on is installed, then the add-on's own tab, with a bar when an update is out and a button to remove it |
| `soundboard/features/triggers/triggershost.py` | Onion Board as the Onion Watch add-on's host: the board's sounds and playing them (a ringing trigger loops in the headphones), `Config.screen`, the trigger pictures' folder, the theme's colours |

### Up next

| file | what it does |
|---|---|
| `soundboard/features/upnext/tab.py` | the Up next tab: what's playing, the queue and what each running autoplay plays next, in the pop-up's rows (`ui/player/upnext.py`) |

### Voice

#### Voice tab and live controls

| file | what it does |
|---|---|
| `soundboard/features/voice/backdroprow.py` | the voice changer's Background card (built-in sounds and board sounds behind your voice) and its Speed and pitch pop-up |
| `soundboard/features/voice/groupbar.py` | the bar over the voice cards on the Voice changer, AI voices and Languages cards: the group dropdown (with counts), the search box and the cards / list switch |
| `soundboard/features/voice/livevoice.py` | the Languages card's live voice: Start, translating for the AI voice or voice changer, the helper's events |
| `soundboard/features/voice/voicebar.py` | the bar of a voice with no cards of its own (the computer voice, a voice server's): picture, name, kind, Effects, Edit |
| `soundboard/features/voice/voicedrawer.py` | Quick pitch and bass edits, with private samples, in both voice libraries |
| `soundboard/features/voice/voicepanel.py` | the Voice tab: lays out its cards and bottom bar; its parts are mixins in the four files below |
| `soundboard/features/voice/voicestatus.py` | the Voice tab's status bar: your mic level and a chip for everything changing what others hear |
| `soundboard/features/voice/voiceswitch.py` | the Voice tab's on / off: each voice (voice changer, AI voice, computer voice) or all together with Undo, and the voice that's on saying the translated lines |

#### AI voice browsing, imports, inference and training

| file | what it does |
|---|---|
| `soundboard/features/voice/ai/aivoicebrowser.py` | the AI voices card's *Hear it* samples and the *Make your own voice* editor (blend two voices, deeper/brighter, how high) |
| `soundboard/features/voice/ai/aivoicecards.py` | the AI voices card's voice cards (chips, Favorites, Simple / Advanced and `ai_detail`, their pictures) and the bar under the voice that's on |
| `soundboard/features/voice/ai/aivoicelook.py` | the AI voices add-on's voices without the card: the list (`read_voices`) and each one's picture (`voice_icon`) |
| `soundboard/features/voice/ai/aivoicefx.py` | an AI voice's Edit voice: the voice changer's window on that AI voice's own effects (kept per voice, run on it before the voice changer's) and its pitch |
| `soundboard/features/voice/ai/aivoiceimport.py` | the AI voices card's *Import a model* section (`ImportSection`): its voice cards, the + card and drop target, the owner tick (`ImportDialog`), progress with Stop, errors with Try again |
| `soundboard/features/voice/ai/aivoicemine.py` | the AI voices card's own voices (make, edit, delete with Undo), pitch and the backup voice |
| `soundboard/features/voice/ai/aivoicepanel.py` | the Voice tab's AI voices card: *Get AI voices*, install, remove, the add-on's voices (Onion voices) and the voice servers' cards with *Add voices* (Computer voices), on four tabs (Onion, Trained, Clip and Computer voices; the open one is saved); its parts are mixins in the three files below |
| `soundboard/features/voice/ai/aivoicerun.py` | the AI voices card's settings, start / stop, CPU readout and what it says while starting, running or failing |
| `soundboard/features/voice/ai/aivoicesections.py` | the AI voices card's sections, one per place the voices come from: `SourceSection` (a heading with an icon, a status pill and a ⋯ menu for Update / Remove, one line on what its voices do, then its own voices) and `GetBox` (an add-on not set up yet: picture, words, Get, progress) |
| `soundboard/features/voice/ai/clipvoicesection.py` | the AI voices card's *Sounds in a clip's voice* section (the Voice from a clip add-on): getting the add-on, how fast it is on this PC (for sounds only), your clips with Add a clip (`AddClipDialog`) and remove with Undo; `add_to_catalog` puts your clip voices in a sound's voice picker |
| `soundboard/features/voice/ai/trainvoicesection.py` | the AI voices card's My trained voices section: why this PC can't train (no NVIDIA card: *Train on Google Colab*), getting the voice trainer add-on, *Train a voice*, a row per voice being trained; `TrainControl` owns the training that's running (one at a time), apart from any window |
| `soundboard/features/voice/ai/trainvoicewizard.py` | *Train a voice*: a modeless window of three pages, your clips (drop, add or record; a name; the permission tick), cleaning them, then training with Stop / Resume until it's one of your voices |

#### Text to speech, languages and spoken history

| file | what it does |
|---|---|
| `soundboard/features/voice/speech/computervoices.py` | Computer voices' downloads on the AI voices card: a card per downloaded voice (click: it reads your typed lines) and *Download voices*, which opens `CatalogWindow` (search, language filter, Hear it, Download / Remove per voice) |
| `soundboard/features/voice/speech/pocketttssection.py` | AI voices' *Type in a clip's voice* section (Pocket TTS): *Get Pocket TTS*, its install, a card per clip voice (on, it reads your typed lines; right-click to hear or remove it) and *Make a voice* (`MakeVoiceDialog`: a clip, a name and the *I own this voice or have permission* tick) |
| `soundboard/features/voice/speech/saybig.py` | the Say bar's Long text pop-up (each line said in turn) and the Quick-type box hotkey's small box on top of other programs |
| `soundboard/features/voice/speech/sayhistory.py` | the Say bar's history pop-up: every line said (typed, hotkeys, control API, chat), to say again, copy, edit or save as a sound; kept in the speech settings |
| `soundboard/features/voice/speech/speechinstall.py` | the Languages card's downloads and installs: Windows voices, translation models, speech recognition |
| `soundboard/features/voice/speech/speechlangs.py` | the Languages card's translation: picking and downloading a language, the live voice speaking in it, who says the lines |
| `soundboard/features/voice/speech/speechpanel.py` | the Voice tab's Languages card: text-to-speech, live voice-to-speech, translation; its parts are mixins in the three files below |
| `soundboard/features/voice/speech/speechsay.py` | the Languages card's text-to-speech: saying a typed line, saving it as a sound, the computer voices and their settings |
| `soundboard/features/voice/speech/speechtiles.py` | the Languages card's language cards: their pictures, chips, favorites and Simple / Advanced cards |

#### Voice effects, presets and microphone cleanup

| file | what it does |
|---|---|
| `soundboard/features/voice/effects/cleanmicpanel.py` | Clean mic's panel, made and owned by the main window (`MainWindow.clean_mic`, so it runs without the Voice tab) and shown on Settings → Audio's Your mic page: on / off (switching off asks first, `ask_off`), the Mic settings button (offering Strong's download when it's picked), your mic and the cleaned mic's meters, and Hear the difference (5 s recorded, played as it was and cleaned, in your headphones) |
| `soundboard/features/voice/effects/cleanmicsettings.py` | Clean mic's Mic settings, laid out like a voice chat app's: presets, Input volume, Input sensitivity (automatic or a level on a live bar), Noise suppression (Off, Light, Normal, Strong) and Automatic gain control |
| `soundboard/features/voice/effects/effectspopup.py` | the voice bar's Effects pop-up: bundled CC0 background sounds, board sounds and the extra Robot, Radio, Echo and Reverb on top of any voice, one slider and a ✕ each |
| `soundboard/features/voice/effects/voicedials.py` | Edit voice's starter voices, dials and final blend and level controls, shared with the effect rows |
| `soundboard/features/voice/effects/voiceadvanced.py` | Edit voice's editing area for Simple and Advanced: the searchable effect library (a tile adds an effect), the effects in the voice in processing order (layers grouped under them) and the picked effect's settings (Simple: two, then More settings; Advanced: every setting with a number box, recipes, randomize locks, Move up/down); edits the effect rows the old cards hold |
| `soundboard/features/voice/effects/voicedesigndialog.py`, `soundboard/features/voice/effects/describe.py`, `soundboard/online/services/aichat.py` | The voice changer's Describe a voice card: describe a voice and an AI service you have a key for (OpenAI, Anthropic, Gemini, OpenRouter; one small adapter each) picks the voice changer's effects; its answer is read as a mix like any other, and the keys stay in Windows Credential Manager |
| `soundboard/features/voice/effects/voicefxcards.py` | part of `VoiceFxPanel`: the effect cards: what's on top of the voice, the delay it adds, new effect types, folding and laying out the cards |
| `soundboard/features/voice/effects/voicefxpanel.py` | the Voice tab's voice changer card (`VoiceFxPanel`): picking, saving and sharing voices, Edit voice's effect cards |
| `soundboard/features/voice/effects/voicefxsaved.py` | part of `VoiceFxPanel`: your saved voices: naming, saving, renaming, deleting (with undo), a tile's menu, and voice codes |
| `soundboard/features/voice/effects/voicefxtiles.py` | part of `VoiceFxPanel`: the voice tiles: rolling a random voice, hearing one, the tiles and where they go (grid or list, groups, favourites, search) |

#### Voice cards and saved live setups

| file | what it does |
|---|---|
| `soundboard/features/voice/presets/combolook.py` | a voice combo's picture and words, for the Voice tab and for Live controls (which reads only what its combos need, without making the Voice tab) |
| `soundboard/features/voice/presets/livesetups.py` | My voice combos in the three Live controls (`MainWindow.livesetups`): picks a setup, makes a sound again in its AI voice before it plays, Cancel |
| `soundboard/features/voice/presets/voicecards.py` | the Voice tab's cards and tabs: each card's head and badge, switching tabs, the status bar's chips and the cards' on / off states |
| `soundboard/features/voice/presets/voicecombos.py` | the Voice tab's side of My voice combos: what's on as a setup, turning one back on, its share code, picture and words |
| `soundboard/features/voice/presets/voicepics.py` | Pick a picture for one of your voices (saved voice changer voices, your own AI voices): the app's pictures, a file or a pasted one; kept as a square PNG |
| `soundboard/features/voice/presets/voicesetupsbar.py` | the Voice tab's Voice combos tab: your combos as cards that list their parts, save what's on, turn one back on, rename, share, delete with Undo |
| `soundboard/features/voice/presets/voicetiles.py` | the voice changer's voice cards (`VoiceTile`, Simple or Advanced with `fx_detail`), the groups they're shown in, their sizes, and `BigSwitch` |

#### Voice add-ons and server management

| file | what it does |
|---|---|
| `soundboard/features/voice/addons/voiceaddons.py` | finding the Voice tab's add-ons again (installed, removed, going on or offline) and the Custom voices dialog (opened from AI voices) |
| `soundboard/features/voice/addons/voiceaddserver.py` | Add a voice server: pick Kokoro, AllTalk, openedai-speech or another, Find voices lists what it has as ticks, each ticked voice saved as a card of its own |
| `soundboard/features/voice/addons/voiceservers.py` | the Custom voices dialog's voice servers: a row each with whether it answers, its on / off switch and its settings |

### Main window

#### Window lifecycle and controller coordination

| file | what it does |
|---|---|
| `soundboard/ui/window/aboutcontrol.py` | the main window's About menu (`MainWindow.aboutctl`), in groups: Community, Performance, Window (App size, Turn into Bun) |
| `soundboard/ui/window/buncontrol.py` | Bun mode in the main window (`MainWindow.bunctl`): the window goes and the floating Bun takes its place, Back / Open the full board, Bun saying the toasts, starting as Bun |
| `soundboard/ui/window/controller.py` | the base of the main window's feature controllers: a QObject the window owns, so timers and signals aimed at a controller stop with the window |
| `soundboard/ui/window/dropveil.py` | the veil over the window while files are dragged in: "Drop to add 4 files" |
| `soundboard/ui/window/enjoycontrol.py` | *Enjoying Onion Board?* (`MainWindow.enjoyctl`): a card in the middle of the dimmed window with Bun's survey, a thumb up or down and a line of words, asked at a calm moment after a start; sends with `usage.survey` |
| `soundboard/ui/window/ffmpegcontrol.py` | FFmpeg in the main window (`MainWindow.ffctl`): the check at start-up, getting it by itself when it's missing or won't start (tried again quietly for a few minutes, and at once when the PC is back online), Fix it / Get FFmpeg / Reinstall, and the top bar with how far it is and Stop |
| `soundboard/ui/window/hearcheck.py` | *Hear what they hear* in the main window (a mixin): the switch, the speakers warning, stopping when the mic squeals |
| `soundboard/ui/window/hotkeycontrol.py` | hotkeys in the main window (`MainWindow.hkctl`): registering them (per category when they follow it), what each key does pressed or let go, MIDI and instant replay, setting a sound's, a category's or an app-wide key (a combo does one thing), the keyboard menu, all hotkeys off |
| `soundboard/ui/window/invitecontrol.py` | the "{name} invited you to Onion Board" toast on a first start, from the installer's `invited-by` note (`soundboard.core.community.invite`) |
| `soundboard/ui/window/konami.py` | The Konami code typed in the main window: every Bun on screen cheers, a toast, and the Old School achievement |
| `soundboard/ui/window/mainwindow.py` | the main window: pads, transport, tabs, the audio panel, test mode |
| `soundboard/ui/window/numberkeys.py` | play by number (`MainWindow.hkctl.numbers`): each sound's number, the digits typed while a key is held, and the hotkeys in their way |
| `soundboard/ui/window/numberlist.py` | play by number's small list on top of the game: the sounds the digits typed so far can still become |
| `soundboard/ui/window/mouseback.py` | the mouse's back side button presses the page's Back (`mark(button)`), as in a browser: Free sound packs, Settings, search results, the setup guide |
| `soundboard/ui/window/netcontrol.py` | the main window following the network and privacy switches (`MainWindow.netctl`): Offline mode, a feature switched off, the proxy / Tor and remote-control lines on the output card, how far Tor is |
| `soundboard/ui/window/spacekey.py` | Space plays / pauses on the Sounds and Radio tabs wherever the focus is (not in text boxes, or on a button reached with Tab) |
| `soundboard/ui/window/taboff.py` | what stands in, hidden, for a tab switched off in *Settings → Tabs* (`Config.tabs_off`): the real Apps / Triggers / Voice tab is never built (Radio's stand-in is `RadioOff`) |
| `soundboard/ui/window/tickcontrol.py` | the main window's tick (`MainWindow.tickctl`): the timer that moves the meters, the now-playing time and the pads' progress, how fast it runs (fast while something moves and the window is seen, slower when quiet or hidden), waking it |
| `soundboard/ui/window/updatecontrol.py` | Onion Board's own updates in the main window (`MainWindow.updctl`): the check (and Onion Watch's), the update card's states, the download with Cancel, installing it, What's new |
| `soundboard/ui/window/footpanel.py` | shared surface and divider for the player and mixer rows |
| `soundboard/ui/window/windowbuild.py` | building the main window's parts (`MainWindow.builder`): the frame (tab rail, tabs, mixer strip, the bars on top); the pages come from the page mixins in Sounds, Setup and Player; runs once while the window is made |
| `soundboard/ui/window/windowlife.py` | MainWindow's life (a mixin): the tray icon and its menu, quitting and restarting, Windows ending the session, starting with Windows, the usage count |
| `soundboard/ui/window/windowoptions.py` | MainWindow's settings changes (a mixin): `set_option` and saving, Use less CPU for voice, the EQ, pad width, single click, the master switch (`set_sending`) |
| `soundboard/ui/window/windowparts.py` | `WindowParts`, the base of MainWindow's mixins below: the window's parts `WindowBuilder` makes, and (for the type checker only) what MainWindow provides; empty at run time |
| `soundboard/ui/window/winwatch.py` | one event filter on the main window's own native window, for what watches the whole window (Space, the drop veil); no app-wide Python filter |

#### Memory monitoring and resource details

| file | what it does |
|---|---|
| `soundboard/ui/window/resources/resourcedetail.py` | a debug run's extra part of the resource monitor, behind its *Details* button (`debugrun.ON` only, English only): CPU by thread, RAM by part, helper programs, disk use, handle counts and the biggest DLLs, also in Report a problem |
| `soundboard/ui/window/resources/resourcemonitor.py` | Onion Board's own CPU and RAM and the sounds folder's size, and scheduled or manual RAM cleanup from the Sounds toolbar and Bun's menu |

#### Window sizing, language and theme changes

| file | what it does |
|---|---|
| `soundboard/ui/window/appearance/fitcontrol.py` | the main window fitting its size (`MainWindow.fitctl`): what gives way as it gets smaller (the rail, the mixer, the category bar, the Setup page's columns, the toolbar), the mini player, laying it all out again |
| `soundboard/ui/window/appearance/windowsizes.py` | *App size* in Bun's menu: the window's ready-made sizes (Full, Normal, Small, Mini, Phone), its top left corner staying put |
| `soundboard/ui/window/appearance/sizeswap.py` | one window size turning into another in one screen frame: a picture of the window as it was stays up while the real one changes size and paints hidden |
| `soundboard/ui/window/appearance/languagecontrol.py` | the main window's language (`MainWindow.langctl`): offering Windows' language once, turning it down, switching |
| `soundboard/ui/window/appearance/livesize.py` | the window's edge being dragged (Windows' WM_ENTERSIZEMOVE / WM_EXITSIZEMOVE, WM_SIZING): a still picture of the window while the edge moves, a new size at most every 16 ms, laid out once when the edge rests or is let go (letting go measures it all fresh) |
| `soundboard/ui/window/appearance/themecontrol.py` | the main window's look (`MainWindow.themectl`): applying a theme, the Live colour, the background texture, the live tab's tint, the onion logo |
| `soundboard/ui/window/appearance/themecover.py` | a still of the window with Bun over it while a theme switch restyles every widget, faded in and out (the kit's `style/cover.py`): never a half-styled frame or a flash |

#### Alerts, status messages, tips and notifications

| file | what it does |
|---|---|
| `soundboard/ui/window/notices/achievepop.py` | the "Achievement unlocked" pop-up: a console-style toast at the bottom middle of the screen (an orb pops, a bar slides out with the points and name), over games, never taking focus or clicks; queued one at a time, from any thread (`achievements.on_unlock`), with its chime in the headphones only |
| `soundboard/ui/window/notices/achievechime.py` | the achievement pop-up's chime, made in code: a rising bloop, a bright bell chord and a short stereo echo |
| `soundboard/ui/window/notices/addonnotice.py` | *Last time Onion Board closed while installing …* (`MainWindow.addonctl`): the top bar at the start after an add-on install was cut off (`addonmarks`), with Install again (goes where it's installed and starts it) and Not now |
| `soundboard/ui/window/notices/alertcontrol.py` | the urgent bar in the main window (`MainWindow.alertctl`): an important fix for Onion Board or Onion Watch, Discord's own settings hurting your sounds, apps recording your mic around the mic effect; one at a time, each can be hidden |
| `soundboard/ui/window/notices/statuscontrol.py` | what the main window says about its audio (`MainWindow.statusctl`): the devices' status line and card, and the Setup tab's flow (what you hear, what others hear, the set-up buttons and which one is the main one) |
| `soundboard/ui/window/notices/tipcontrol.py` | tips and help in the main window (`MainWindow.tipctl`): a tip once things settle, Show me, tips off, a tab's About this tab, the mic tips, the Help menu |
| `soundboard/ui/window/notices/windowtoasts.py` | MainWindow's toasts (a mixin): `toast`, `say`, `tell`, `unsay`, where the cards stand and how they show, growing the window when a shrunk card is clicked |

#### Tab creation, switching and visibility

| file | what it does |
|---|---|
| `soundboard/ui/window/tabs/livedot.py` | marks a tab whose feature is live (a highlight-coloured icon, with the rail's bar beside it, or a small dot), e.g. the Voice tab while your voice is being changed |
| `soundboard/ui/window/tabs/moretabs.py` | *+ More tabs*' dropdown: a card for each switched-off tab (its picture, what it's good for, Add) |
| `soundboard/ui/window/tabs/tabcontrol.py` | the main window's tabs (`MainWindow.tabctl`): which are on and shown, switching them on and off, the More tabs menu, a tab's right-click menu, moving a tab's place, counting which tab was opened |
| `soundboard/ui/window/tabs/windowtabs.py` | MainWindow making its tabs (a mixin): Radio, Voice, Apps, Triggers and Store or their stand-ins when switched off, the Store's links and samples, sharing a voice, loading the Onion Watch add-on |

### Navigation rail

| file | what it does |
|---|---|
| `soundboard/ui/rail/tabinfo.py` | stable tab keys and indices, labels, descriptions and saved rail order |
| `soundboard/ui/rail/sidebar.py` | the tab rail down the main window's left: one icon per tab, opened out to show their names (the tab widget's own bar is hidden) |
| `soundboard/ui/rail/railsizes.py` | the tab rail's sizes (shut, open, its buttons and icons), shared by the rail's parts |
| `soundboard/ui/rail/railtabs.py` | the tabs on the rail: the tab widget whose own bar is hidden (`SideTabs`), a rail button per tab (`RailTab`), a tab's "New" pill |
| `soundboard/ui/rail/onaircard.py` | the rail's On Air card (`OutputBlock`): the Live switch, who's listening, Stop all and the status lines under them (`Line`: offline, Tor, proxy, remote control) |
| `soundboard/ui/rail/updatecard.py` | Onion Board's own update at the rail's foot (`UpdateCard`): a small card open, a button with a filling ring shut |

### Player and queue

| file | what it does |
|---|---|
| `soundboard/ui/player/transportcontrol.py` | the main window's transport and what plays behind it (`MainWindow.transctl`): the play / pause / stop / seek row, the playing sound's picture as the board's background, a sound's video |
| `soundboard/ui/player/playerbuild.py` | building the mini player and the mixer strip (`PlayerBuild`, a mixin `WindowBuilder` inherits) |
| `soundboard/ui/player/playbackcontrol.py` | playing sounds in the main window (`MainWindow.playctl`): a pad played, queued or waiting its turn, the now-playing chips and Up next, Space, play / pause, stop, skip, seek, play the last one again, a random sound, the cue beep, the effects preview |
| `soundboard/ui/player/upnext.py` | Up next above the pads: one chip with how many sounds wait, and its pop-up list (every name, a ✕ on each, Clear); its rows (`WaitingRows`) are the Up next tab's too |

### Shared widgets

#### Shared UI utilities

| file | what it does |
|---|---|
| `soundboard/ui/kit/a11y.py` | screen-reader names for icon-only controls, taken from their tooltips as the focus moves |
| `soundboard/ui/kit/appstate.py` | stops decorative animations (logo, mascots, live dot) while another program is in front |
| `soundboard/ui/kit/autoscroll.py` | middle-click scrolling: the wheel pressed over anything that scrolls, then moved (listens to each window, not the app) |
| `soundboard/ui/kit/busy.py` | click feedback for buttons: a greyed-out *Scanning…* while the work runs, then a short *✓ done* on the button (`run_busy`, `hold`, `flash`) |
| `soundboard/ui/kit/copying.py` | everything that goes on the clipboard: checks it got there, tries again for two seconds while another program holds it, and only then *Copied* or *Couldn't copy* |
| `soundboard/ui/kit/ytahead.py` | a YouTube card the mouse rests on (web search, Community) is looked up ahead (`ytfetch.look_ahead`), so *Play* / *Add* start sooner |
| `soundboard/ui/kit/slowsave.py` | saving a recording (as a saved clip or a pad) on a worker, one after another: "Saving the clip…" while it takes a moment; a quit, a restart and an update wait for it |
| `soundboard/ui/kit/deleted.py` | the Recently deleted window (Bring back / Delete for good) |
| `soundboard/ui/kit/librarysize.py` | Library size, usage bar and limit slider shared by Sounds, Setup and Settings |
| `soundboard/ui/kit/lite.py` | lite mode (Settings > General): the switch the animations, Bun, the logo and the textures ask, and whether this PC looks slow enough to suggest it |
| `soundboard/ui/kit/dragging.py` | `run(drag, source)`: every drag in the app goes through it, so what's dragged can be deleted, or its window closed, while the button is still held |
| `soundboard/ui/kit/padlook.py` | a sound card's shape and its words' colours, readable in every theme |
| `soundboard/ui/kit/pad.py` | one sound's pad (`Pad`): the hand-painted button on the board (picture, how far it has played), its sizes and colours |
| `soundboard/ui/kit/padgrid.py` | the board: `PadGrid`, the grid that lays out the pads (the empty board's Bun, dropped files) |
| `soundboard/ui/kit/plaintext.py` | `plain_tip`: text from outside the app (web titles, names from boards, backups and packs) as rich text that says exactly that text, for tooltips and message boxes (Qt reads HTML-looking text as HTML); `isolated`: a name read its own way inside a line of another script |
| `soundboard/ui/kit/reveal.py` | Boxes that fold away and out instead of blinking (the Setup tab's mic card), and the green flash when the mic starts working |
| `soundboard/ui/kit/tabhelp.py` | a tab's About this tab card on the shared frame: each tab's subtitle and points (`tab_card`), Bun or Hoot in its header |
| `soundboard/ui/kit/toast.py` | the result cards in the window's bottom corner (`busy.toast` / `MainWindow.toast`): green / yellow / red, up to three stacked above the player, a repeat counted as ×2, an action button (Undo, See why), Copy on problems, a bar for progress |
| `soundboard/ui/kit/windowfade.py` | a window's own see-throughness, only where the system has one (Wayland has none: windows come and go at once) |
| `soundboard/ui/kit/topbar.py` | `TopBar`: the one look of every bar across the top of the window (a stripe in its tone, icon, bold heading then the rest, buttons, ✕, all centred however the words wrap) |
| `soundboard/ui/kit/version.py` | version label for installed and source builds |
| `soundboard/ui/kit/weblinks.py` | web links (http/https/mailto) open through a helper started with the user's own environment, so a browser the app starts doesn't inherit the relay's proxy variables |
| `soundboard/ui/kit/wheelguard.py` | mouse wheel scrolls the page instead of changing sliders / dropdowns (installed per widget); the app style (`AppStyle`): snug dropdowns, and submenus that open just outside their menu |
| `soundboard/ui/kit/widgets.py` | small shared widgets (the placeholder fitter, the inline name box, the window's painted root, click focus, `SteadyTabs`), and where the hand-painted widgets below are imported from: it re-exports them all |
| `soundboard/ui/kit/worker.py` | `run(fn, signal, name, error=…)`: work on a thread whose answer always comes back to the UI, the error value when it raises (so no busy flag or button stays stuck), nothing when its owner is gone |

#### Panel components, labels and layouts

| file | what it does |
|---|---|
| `soundboard/ui/kit/panels/panel.py` | the bar, card and heading helpers every tab is built from, icon, info, fold and reset buttons, tiles, the view toggle and the empty list's picture; the volume boxes, the equalizer, `Flow` and `CardGrid` live in the `panel*` modules below (still importable from here) |
| `soundboard/ui/kit/panels/panelcontrols.py` | `VolumeControl` (slider + typed %), `EqPanel` (the equaliser) and `UndoBar` (`panel` re-exports them) |
| `soundboard/ui/kit/panels/panellabels.py` | a section's title, a number label as wide as its widest value, a hint's muted words (`panel` re-exports them) |
| `soundboard/ui/kit/panels/panellayouts.py` | `ShownStack`, keeping focus off a page switched away, `Flow` (wrapping) and `CardGrid` (`panel` re-exports them) |

#### Dialog frames, confirmations and error reporting

| file | what it does |
|---|---|
| `soundboard/ui/kit/dialogs/closeask.py` | the question on the first press of the window's ✕: keep running in the tray, or close fully |
| `soundboard/ui/kit/dialogs/crashdialog.py` | the "Onion Board hit a problem" dialog (when start-up fails, or *See report* in Settings → About): the report, *Copy report*, *Report on GitHub* (copies it, opens a new issue in the browser), *Open folder* |
| `soundboard/ui/kit/dialogs/failreport.py` | "Didn't work? Send us a report" under a mic failure (the setup guide's mic test, the mic effect's set-up): opens *Report a problem* with the error code |
| `soundboard/ui/kit/dialogs/feedbackdialog.py` | *Send feedback*: "What would you improve?" picks (also sent with the usage count, `usage.improve`) and a text box |
| `soundboard/ui/kit/dialogs/filewindow.py` | every open, save and folder window (`open_file`, `open_files`, `save_file`, `pick_folder`; never `QFileDialog` directly): Windows' own on a thread of its own, and Qt's when that one is stuck, so the app never hangs with it |
| `soundboard/ui/kit/dialogs/messagedialog.py` | what *Send feedback* and *Report a problem* share: the text box, the reply line, sending, the thank you with the Discord |
| `soundboard/ui/kit/dialogs/reportdialog.py` | *Report a problem*: with the app's log or without it (*See what's in it* shows it), then the report's number and an optional GitHub issue |
| `soundboard/ui/kit/dialogs/modalframe.py` | the one look of pop-up cards and small modals: `ModalFrame` (rounded raised panel: mascot, title, subtitle and ✕ in the header, points with an icon, one main button), `InfoCard`, the ready-made pop-up around it, and the small modals in place of message boxes: `confirm`, `ask_text`, `ask_choice`, `notice` |
| `soundboard/ui/kit/dialogs/modals.py` | every dialog stays see-through until its first paint (no white flash on Windows); a left click on a window a modal dialog blocks closes that dialog as Cancel, unless it has `KEEP_OPEN` |
| `soundboard/ui/kit/dialogs/oops.py` | The red "didn't work" card: sad Bun, what went wrong, what to do, Try again and Report a problem (search results, the store, the radio map, the voice tab) |
| `soundboard/ui/kit/dialogs/pcrestart.py` | the *Restart my PC* buttons' restart: Windows' `shutdown` started on a thread (starting it held the window up to two minutes), a start that fails handed back to the window |
| `soundboard/ui/kit/dialogs/quietbox.py` | no Windows "ding" from information/warning message boxes (same picture, shown as a pixmap); only critical errors keep their sound |

#### Reusable buttons, inputs and playback controls

| file | what it does |
|---|---|
| `soundboard/ui/kit/controls/choicetile.py` | ChoiceTile (a choice as a fixed-size tile: icon, name, tick, optional level bar; the setup guide's devices) and FoldPill (a small pill that opens something under it) |
| `soundboard/ui/kit/controls/clamplabel.py` | Fixed-height wrapping labels shared by search and Store cards |
| `soundboard/ui/kit/controls/cutcombo.py` | `CutCombo`: a dropdown whose choice ends in "…" when it is squeezed; with `whole_names` the whole choice is its tooltip and the open list widens to it (device boxes, the Store's categories). `paint_box`: what a dropdown paints, plain ones in Arabic too |
| `soundboard/ui/kit/controls/elide.py` | Single-line labels and clickable names for downloads, clips, the queue and speech history |
| `soundboard/ui/kit/controls/glowbutton.py` | `GlowButton`: a primary button with a soft accent glow, for the install a card needs before it works (AI voices, speech recognition) |
| `soundboard/ui/kit/controls/hotkeypick.py` | hotkey names and the key picker: the global hotkey actions (`HOTKEY_GROUPS`, `HOTKEY_ACTIONS`), how a combo reads (`pretty_key`) and the window asking for one (`HotkeyDialog`). Pads, menus, Edit sound and Settings import them from here, so none of them loads the Settings window |
| `soundboard/ui/kit/controls/iconrow.py` | label icons aligned to the first line's capital ink using the current font metrics |
| `soundboard/ui/kit/controls/knob.py` | `Knob`: a slider drawn as a round knob (drag up or down, double-click for no change); Live controls' effects |
| `soundboard/ui/kit/controls/numberbox.py` | every number box takes a typed value on a pause or a click away, and Enter in one presses no window button |
| `soundboard/ui/kit/controls/playbutton.py` | playback button with a smooth circular edge in full and mini views |
| `soundboard/ui/kit/controls/seek.py` | the player's seek row: `CrispSlider`, the click-to-seek `SeekSlider`, the sound name beside it (`NameAndSeek`, `EdgeMatch`) and the time text |
| `soundboard/ui/kit/controls/soundticks.py` | Searchable checklists for Autoplay and Combine sounds |
| `soundboard/ui/kit/controls/titletext.py` | `TitleText`: a title with room above it for the accents of capitals (Ä, É, Ế), which the font draws higher than the height it gives; pop-ups, the setup guide, sound packs, the tab and preset cards |
| `soundboard/ui/kit/controls/volpresets.py` | the ▾ beside *Sounds for others* and *My mic*: a pop-up with Quiet / Normal / Max and an exact volume to two decimals (arrow buttons, wheel); `TitleRename`, the double-click rename of those titles |
| `soundboard/ui/kit/controls/wrapbutton.py` | a push button whose words go onto a second line when the room is too narrow, instead of widening its row past the window (Settings → About's long labels) |

#### Icons, artwork, meters and painting helpers

| file | what it does |
|---|---|
| `soundboard/ui/kit/visuals/art.py` | optional pictures from `assets/art` (voice tiles, the computer voice, its languages); emoji / painted icons when missing |
| `soundboard/ui/kit/visuals/glow.py` | `Glow(button)`: a slow accent glow round the one button a step wants pressed (the setup card's mic button) |
| `soundboard/ui/kit/visuals/icons.py` | the line icons, drawn in code and recoloured with the theme |
| `soundboard/ui/kit/visuals/iconshapes.py` | the line icons' drawings: `SHAPES`, each icon's name to the function that draws it on a 24x24 grid |
| `soundboard/ui/kit/visuals/indicators.py` | the pictures the style sheet draws controls with (tick, radio circle, chevrons), painted in the theme's colours and saved to the temp folder |
| `soundboard/ui/kit/visuals/logo.py` | the app logo: the onion mark (a jack-o'-lantern in Halloween), `app_icon`, `logo_pixmap`, `logo_image` |
| `soundboard/ui/kit/visuals/meters.py` | painted gauges: the level meter, the EQ curve, the loading bar and the "now playing" equalizer |
| `soundboard/ui/kit/visuals/pixels.py` | `snap_to_pixels` (from the style kit's `appstate.py`): every hand-painted widget calls it first so its edges land on whole pixels at 125 % / 150 % scaling |

#### Responsive layout, focus order and sizing

| file | what it does |
|---|---|
| `soundboard/ui/kit/layout/fit.py` | dialogs grow to fit their wrapped text instead of clipping it (`fit.watch(self)` in every dialog's `__init__`) |
| `soundboard/ui/kit/layout/focuschain.py` | `next_in_focus` and `previous_in_focus`: a step along Tab's order that doesn't leave PySide thinking the widget it returns is a child of the one asked |
| `soundboard/ui/kit/layout/labelside.py` | `keep_side`: in Arabic every label's and text box's words sit on the app's side, names in Latin letters too; `keep_names`: a name in a dropdown is read its own way (`AppStyle` calls both for each widget) |
| `soundboard/ui/kit/layout/layouts.py` | `take_out` and `widget_at`: take an item out of a layout, or read its widget, without leaving Qt items or PySide wrappers behind |
| `soundboard/ui/kit/layout/responsive.py` | small windows: what hides, in which order, as the window shrinks |
| `soundboard/ui/kit/layout/steadyscroll.py` | `SteadyScroll`: a scroll area that keeps its bar's room free while the bar is hidden, so nothing moves sideways as it comes or goes (Autoplay, Setup, the setup guide) |
| `soundboard/ui/kit/layout/steps.py` | `finish`: runs a widget's piece-at-a-time making (a generator that yields between pieces) to the end at once; a tab's first open drives it a few pieces a frame instead (`TabControl._step`), so its loading circle keeps turning |

#### Themes, language selection and styling

| file | what it does |
|---|---|
| `soundboard/ui/kit/appearance/langpick.py` | the language picker (Settings → Appearance → Language): a drop-down of languages, each with its letter coin and its own name, with a search |
| `soundboard/ui/kit/appearance/restyled.py` | sizes worked out from a widget's text (`measured`, `on_restyle`), worked out again when its style or font changes: the window is built with the app's style sheet off (`theme.styled_after`) and `again()` re-runs them all once it's back on. Also `look`: a style property that restyles only when it changes, and inside `held()` (the window fitting itself) only once, at the end |
| `soundboard/ui/kit/appearance/theme.py` | the current theme (its colours from the style kit's `palettes.py` → stylesheet, also read by the painted widgets); it re-exports the logo and the style sheet text |
| `soundboard/ui/kit/appearance/themecards.py` | Theme cards and grid shared by Setup and Settings |
| `soundboard/ui/kit/appearance/themesheet.py` | the app style sheet's text (`STYLE`, `POLISH_STYLE`, `OUTLINE_STYLE`), filled with a theme's colours by `theme.stylesheet()` |

### Mascot

Sorted by what the file does: `draw/` is Bun's picture and its parts, `alive/` the animated widget, his acts beside titles and Bun mode, `skits/` his idle skits, `games/` his games and their sounds, `pictures/` his pictures for single places in the app, `brand/` the logos and the start-up splash.

| file | what it does |
|---|---|
| `soundboard/ui/bun/draw/bunny.py` | Bun the mascot, drawn in code (setup guide and installer art) |
| `soundboard/ui/bun/draw/bunpalette.py` | Bun's colours and the spots on his 100 x 120 canvas (`bunny` re-exports them) |
| `soundboard/ui/bun/draw/bunshapes.py` | the small painting helpers Bun is drawn with: ellipses, glows, shading, strokes, arcs, his paw pads |
| `soundboard/ui/bun/draw/bunprops.py` | what Bun holds and wears on top: his props, the nightcap, the music notes, stars and sparkles |
| `soundboard/ui/bun/draw/bunposes.py` | Bun's still pop-up poses (`POSES`): a prop in his paws plus a face, shown by `ModalFrame(mascot="bun:<pose>")` |
| `soundboard/ui/bun/draw/bunsymbols.py` | what flies out of Bun's headphones besides notes, by theme (every theme its own: Bubblegum's hearts, Vampire's bats and blood drops, Toxic's radiation signs, ...) and how each is drawn |
| `soundboard/ui/bun/draw/bunbubble.py` | Bun's speech bubble, the same wherever he talks (his widget, the games, Bun mode): beside his face, its tail pointing at his mouth |
| `soundboard/ui/bun/alive/bunnywidget.py` | Bun animated: bobs, blinks, talks along with your mic and throws music notes |
| `soundboard/ui/bun/alive/bunbits.py` | the animated Bun's timings, colours and small parts: blinks, springs, dancing to hits, the floating notes and the dust, junk and sparks round him (`bunnywidget` re-exports them) |
| `soundboard/ui/bun/alive/bunbuild.py` | part of `BunnyWidget`: the building act (`build()`, `stop_building()`) and the dust, junk and sparks it throws |
| `soundboard/ui/bun/alive/bundance.py` | part of `BunnyWidget`: dancing to what's playing and the springy layer over his pose |
| `soundboard/ui/bun/alive/bunpaint.py` | part of `BunnyWidget`: painting his kept picture, the speaker and gadget he builds, the flying bits, his bubble, dust and scuffle |
| `soundboard/ui/bun/alive/bunmode.py` | Bun mode: the mini player as a floating Bun over everything, showing what the app is doing |
| `soundboard/ui/bun/alive/bunacts.py` | Bun at work beside a window's title (`ActBunny`, an act on a loop and one-offs): snipping a waveform in Edit sound, the mic and a REC light in Record a sound, a bin in Recently deleted, a parcel in Free sound packs, a present in What's new |
| `soundboard/ui/bun/skits/bunskits.py` | Bun's idle skits, one per theme outfit (Blood Moon's cheese moon, Retro 98's "deal with it" shades, ...) and juggling for the rest: functions of time that pose him and queue drawings, played by `BunnyWidget` now and then while he's idle |
| `soundboard/ui/bun/skits/bunskitkit.py` | what Bun's skits are made of: the `Kit` a skit fills in for a frame, the timing curves and the small drawings they share (`bunskits` re-exports them) |
| `soundboard/ui/bun/skits/bunskitsprops.py` | the theme skits from Blood Moon to Toxic: the cheese moon, the shades, the propeller, the frog's fly, ... the Geiger counter |
| `soundboard/ui/bun/skits/bunskitsmoves.py` | the theme skits from Forest to Flashbang: the falling leaf, coffee, the coconut, ... the laptop and the flashbang |
| `soundboard/ui/bun/games/bunpong.py` | the Easter egg: poke Bun enough and he challenges you to a game picked at random; the dialog the games play in (its sounds: `pongsounds.py`) |
| `soundboard/ui/bun/games/bunpongbase.py` | what Bun's games share: the court's colours and timings, sparks and speech bubbles, and `Game`, the base every game builds on (`bunpong` re-exports it) |
| `soundboard/ui/bun/games/bunpongcourt.py` | Pong itself (`Court`): serving, Bun's paddle guessing where the ball goes, your paddle, hits and rallies (`bunpong` re-exports it) |
| `soundboard/ui/bun/games/bungames.py` | Bun's other Easter egg games: dodgeball, home run, whack-a-Bun |
| `soundboard/ui/bun/games/pongsounds.py` | the Pong game's sounds, made in code: hits that climb a scale through a rally, chimes, cheers; a style of sound per theme |
| `soundboard/ui/bun/pictures/notebun.py` | Bun the note-taker: Send feedback's picture by its heading, a notebook in his paws, scribbling as picks are ticked and words typed, then a bow and a heart on Send; his box fitted to how he looks in the theme |
| `soundboard/ui/bun/pictures/pilotbun.py` | Pilot Bun: the Languages card's install picture, Bun flying a little 3D plane low over a lit, turning 3D Earth (numpy per pixel; the plane depth-buffered; rests after a while; still in lite mode) |
| `soundboard/ui/bun/pictures/scribebun.py` | Bun the scribe: the download banner's picture for a sound with no thumbnail, writing a well-known piece as sheet music on a scroll as the download comes in |
| `soundboard/ui/bun/brand/onionalien.py` | the Onion Alien, the author's mascot, drawn in code like Bun and Hoot: he says the note on Settings > About in a speech bubble, typed out a letter at a time |
| `soundboard/ui/bun/brand/splash.py` | the start-up splash: Bun's act, the name and chasing dots mid-screen while a cold start loads |
| `soundboard/ui/bun/brand/splashacts.py` | Bun's start-up acts (one picked at random each launch), rare Buns, the season's hat, his goodbye wave |
| `soundboard/ui/bun/brand/logowidget.py` | the header logo animated: a breathing glow and sheen, flaring with embers while sounds play |

### Audio engine

| file | what it does |
|---|---|
| `engine/playback/shuffle.py` | the random-sound hotkeys' shuffle bag (every sound once before repeats, never twice in a row) |
| `engine/dsp/liveknobs.py` | the Effects knobs on every playing sound (the speed & pitch popup): bass, treble, muffle, reverb, echo, distortion, the volume and the presets, and the shelf's filter design; the sound work is C++ (`nativefx`, `obengine.cpp`) |
| `engine/dsp/warmup.py` | runs the audio maths with a one-time cost (filters, pitch shifter, reverb, resampler) once on a worker thread soon after the window is up, a bit at a time, so the first live toggle doesn't stutter |
| `engine/dsp/soundfx.py` | per-sound effects: trim, speed / pitch (phase vocoder in C++ + soxr), EQ, boost, reverse and any voice effect (their C++ twins), rendered off the audio thread a piece at a time (`render_into`; `library.render_cached` writes it straight into the cache file, so a long sound is never all in memory); the presets |
| `engine/dsp/renderworker.py` | a slow effects render (a song said in an AI voice, a long sound) in a helper process at low priority, with progress and cancel, so it never stutters the audio or lags the window |
| `engine/dsp/groove.py` | what the playing song sounds like, from the stretch just played: its tempo, where the beats fall and a guess at its style (rock, electronic, hip-hop, calm, speech), and whether it's music at all (a soundbite or someone talking isn't: Bun says it along with it instead); Bun mode's Bun dances to it |
| `engine/capture/replay.py` | Rolling replay buffer, capture isolation and retry delays |
| `engine/capture/appaudio.py` | the Apps tab's capture: lists the programs with an audio session (WASAPI sessions, over ctypes) and taps one program's audio with Windows' per-process loopback (a copy: the program still plays on your speakers), pushed into the engine as its own source; the one module the app, the mic helper and the tests use: the parts below are reached through it, and a name patched on it is patched in the part that uses it |
| `engine/capture/appcom.py` | appaudio's COM plumbing over ctypes: Windows' audio constants and interface ids, the structures, the `Com` wrapper, the device enumerator, playback devices' names and form factors, capture bytes turned into stereo float32 |
| `engine/capture/appprocs.py` | appaudio's running programs: each process's path, start time and .exe description, whether it still runs, its tree's root (shared helpers folded into the program that started them), window titles |
| `engine/capture/appmics.py` | Windows' endpoints asked now (not PortAudio's start-up list): whether a mic opens and is silent (the mic helper runs this, without numpy), a short recording of one, the active devices' names, a watch that says when they may have changed |
| `engine/playback/engine.py` | real-time audio: WASAPI streams (mic in, what others hear out (your mic, the cable or another device), headphones out, the optional stream output for OBS), what each output plays (sounds, radio and captured programs: the native engine's lanes mix it, `enginenative`), pause/seek, live speed / pitch, watchdog. `Engine` itself holds the state and what the UI calls (play, stop, seek, captured programs, radio); the parts below are reached through `engine`, and a name patched on it is patched in the part that uses it |
| `engine/dsp/nativedsp.py` | loads `dsp/obdsp.dll` (from source: `build/dsp/`) and wraps its calls (no DLL: `LIB` is None and `need()` raises, as `dsp`'s filters do: there's no Python stand-in); `HOLD` keeps Python's lock for a call of microseconds, `LIB` lets go of it for a long one |
| `engine/dsp/bakenative.py` | the C++ steps of baking a sound's effects (`obdsp.cpp`'s `ob_stretch_run` and `ob_bake_*`): the keep-pitch stretch, int16 <-> float, gain and clip, the ramps where splices meet, a splice's volume line, the effects' tail, a copied splice's fades; no Python version |
| `engine/playback/nativeengine.py` | loads `engine/obengine.dll` (from source: `build/engine/`) and wraps it (`failed()`: why it didn't load, which the main window shows once as a card; no sound plays then): its lanes, sounds (held while the DLL may read them), the `Params` block mirrored field by field, the rings. One `NativeEngine` per process, its calls one at a time under `lock` |
| `engine/playback/clock.py` | `awake_clock`: seconds the PC was awake (sleep left out), for the freeze watch and the device watch |
| `engine/playback/openwhy.py` | why a sound device didn't open, as one fixed word (unplugged, in use, not allowed, the format...), from miniaudio's, PortAudio's or Windows' number: an unplugged one is no warning, and the reports say the word and the number, never the device |
| `engine/dsp/nativefx.py` | the engine's C++ live effects and ducker on Python's own thread: `nativefx.BusFx` (a Save's bake, the start-up warm-up) and `sendfx.Ducker` (a recording of your voice over what's playing), through `ob_fx_*` and `ob_duck` in `obengine.cpp` |
| `engine/playback/enginenative.py` | the engine's side of the native lanes (a mixin `Engine` inherits): every output plays on one. Every Python output stream keeps running, silent: it's the clock Python keeps each sound's place by. Each block its callback sets the lane up to play the output as things are now (`_native_lane`, `_native_ok`: its settings, voices started there or again after a reopen, the lane heard) and `_native_track` moves each voice on to where the block leaves it, drains the rings and sets the meters from the lane's peak and what it played before the mic (`ob_eng_playing`). What reads what's sent (a test recording, the send tap, headphones hearing what's sent) gets the send lane's own blocks back (`ob_eng_tap`, `_native_tap`), from a device or the mic pump (`MicPumpLink.track`). The headphones' lane plays every way of hearing yourself (`_native_mon_mode`): mic check as others hear it (the send stage with your mic in it), what's sent itself (pushed into its `RING_SENT`) with what isn't sent on top, your voice alone (Test voice, Hear my voice), previews alone; switching fades through silence. Voices start on the lanes with their Python twins, the radio, the mic and captured programs are pushed into the lanes' rings as they come in, and each lane opens and closes with its output's stream (`native_follow`). What a lane can't do is left out and logged once: a voice on the sounds with an effect that has no C++ version plays without it, a sound a lane won't take (for `REFUSED_S`) isn't heard on that output, a 33rd captured program isn't heard, a speed or pitch past the lanes' limits plays at them (the controls never go there). A play take (record from what's playing) is recorded by the lane playing its output (`ob_eng_take`) and put on the take at that output's rate. Straight into the mic, `MicPumpLink` lets `micring.DirectMicStream` start the native mic pump and hands it *Keep my voice at one volume* and hearing yourself (`_native_pump_entry`). `NativeCopy` is *Also play on* on a native lane (past eight: refused, logged) |
| `engine/playback/devicelist.py` | the sound devices PortAudio lists: finding one by its saved name, which are virtual cables and each one's mic side, opening an output at its native rate |
| `engine/playback/portaudio.py` | sounddevice, with PortAudio's WDM-KS device list switched off: the app never uses it, and it wrote past its end when a device came back during a re-scan. A stream also goes on after a block that failed in sounddevice's own code (`_GoOn`), instead of stopping for good. Import `sd` from here |
| `engine/dsp/volumeline.py` | a volume line, a sound's or a splice's (an automation clip's: points anywhere, curves between them): stored, cleaned, played (`gain`), and the Fade sliders' fades on it (`with_fade`) |
| `engine/playback/enginebus.py` | the engine's stream callbacks (a mixin `Engine` inherits): the outputs', silent, whose blocks the native lanes play (`_cb_out`: `_native_lane` and `_native_track`), and the mic's, with the mic block and what it feeds and the howl guard |
| `engine/playback/engineparts.py` | the engine's plain parts: the stream resampler, the sounds' `Voice`, captured programs' `AuxSource`, the device thread and the small sample helpers (`engine` re-exports them all) |
| `engine/playback/soundcache.py` | the engine's sound cache (a mixin `Engine` inherits): each sound's copy at a device's rate, made once off the audio thread, and its low-cut shares; `prepare`, `forget` |
| `engine/playback/enginedevices.py` | the engine's devices (a mixin `Engine` inherits): opening each output and the mic at its native rate, the straight-into-my-mic stream and its cable copies, the watchdog that reopens a stalled stream, `shutdown` |
| `engine/playback/reopens.py` | devices opened and reopened side by side (the watchdog's reopens; the start, a re-scan and a picked device through `each`): once one device's driver has been stuck for `STUCK_S`, the others go on on a thread beside it, all under the device thread's one claim |
| `engine/playback/enginetakes.py` | the engine's recordings (a mixin `Engine` inherits): starting, stopping and handing over the setup test's recording and the mic / playback takes |
| `engine/dsp/howl.py` | the howl stopper: *Hear what they hear* on speakers can make the mic hear itself and squeal; `HowlGuard` (the C++ guard in `obvoice.cpp`, run on the mic block by the engine) catches one loud pure note that holds still and switches the playback off. `is_speaker` tells a speaker from headphones for the warning when it's turned on |
| `engine/dsp/eq.py` | 7-band equalizer and presets: matched peak / shelf bands that keep their analog shape up to Nyquist; a change crossfades in (no clicks) |
| `engine/dsp/dsp.py` | the app's own filter maths (it no longer imports scipy): `sosfilt` / `lfilter` run as block matrix products with a parallel prefix scan for the state (float64 state, so float32 audio stays accurate), Butterworth design, matched EQ bands, `SmoothSos` (click-free design changes), an O(n) running minimum |
| `engine/capture/recorder.py` | the Radio tab's clip recorder: a rolling last-15-seconds buffer plus a recording spooled to disk; `MicTake`, a mic (or what's-playing) recording spooled the same way (Record a sound) |
| `engine/playback/mapped.py` | long sounds stay on disk: decoded cache files over ~30 s (or past a RAM budget) are memory-mapped, and warmed (first second read, the next two minutes prefetched) before they play; the engine keeps the minutes ahead prefetched while they play. `is_stream` / `on_disk` tell a stream (`stream.py`) and a mapped file from audio in RAM |
| `engine/dsp/sendfx.py` | the send stage before what others hear (your mic, the cable or another device): phase-aware mono downmix, lookahead peak limiter, ducking under your voice, levelling your voice |

### Microphone integration

| file | what it does |
|---|---|
| `engine/mic/directmic.py` | straight into my mic: what the app asks of the mic effect (install / repair / remove through the mic helper or Windows' prompt, why a step failed, in words); the one module the app, the helper and the tests use: the parts below are reached through it, and a name patched on it is patched in the part that uses it |
| `engine/mic/micbase.py` | the mic effect's names and places, shared by its parts: its COM class, the registry keys and effect slots it uses on a mic, where its files go |
| `engine/mic/micring.py` | the mic effect's ring (the shared file the board writes what others hear into and the effect publishes the clean mic through) and `DirectMicStream`, the send output on the mic's clock: it starts the native mic pump, which writes the ring, and runs your voice's effects on the clean mic it took; Python never writes the ring (no pump: the effect fills in with your plain mic) |
| `engine/mic/micstate.py` | the mic effect on this PC's mics, read without admin: the recording devices, which carry the effect, its status and the repair checks |
| `engine/mic/micdriver.py` | what a mic's driver tells Windows about its streams (kernel streaming, read-only): an old-style driver, where Windows only runs old-style effects, is told apart here |
| `engine/mic/micdiag.py` | the mic effect's start log: what a set-up did, stage by stage, and on a failure why the effect didn't start, as far as the PC can show it |
| `engine/mic/micadmin.py` | the mic effect's admin part, all the mic helper runs: putting it on a mic and taking it off, Windows' audio restarted around it (mic apps, SteelSeries Sonar, mics left silent), `cli` |
| `engine/mic/sonarkeep.py` | while the app's mic is SteelSeries Sonar's: Sonar's devices noted while the mic works, and set back when Windows' audio restarted and Sonar moved them (its mic onto a silent cable); the look-ups and the setting are directmic's |
| `engine/mic/voicemeeter.py` | Voicemeeter told to restart its audio engine (its remote control DLL): its mics send only zeros after Windows' audio restarted |
| `engine/mic/michelper.py` | the mic helper: the first admin prompt also installs `obmichelper.exe` (the admin part alone, with its own effect DLL) in Program Files and an on-demand SYSTEM scheduled task; after that, setting up, repairing, switching mics and removing go through it without a prompt. Only another effect DLL asks again |
| `engine/mic/safefs.py` | folder work for the mic effect's admin step and the mic helper in folders other accounts can write to: a folder opened once and checked to be a real one, everything in it opened, read, renamed and deleted relative to that handle, links removed and never followed |
| `engine/mic/micprobe.py` | after a set-up works: a quiet probe played into the mic only, found again in the mic by cross-correlation (`score`); other mics with sound before the set-up (`alive`) that send only zeros after it were cut off by it (an app between the mic and a voice chat) |
| `engine/mic/processor.py` | this PC's own processor (`native`: x64, arm64), which an x64 program on an ARM PC isn't told by the usual questions |
| `engine/mic/rawmic.py` | apps that record the mic in raw mode (Discord's Studio profile, some games), which skips the mic effect and so hears none of the sounds |
| `engine/mic/testcheck.py` | analysis for the Record-6s test (finds your voice in the output by cross-correlation) |
| `engine/mic/destination.py` | destination modes (Setup tab / Settings → *Who's listening*), one per voice chat engine: shapes the sounds bus for the listener's voice codec — sub-bass harmonics, a low cut with each sound's level given back, codec ceiling, gentle compressor (custom modes), mono |
| `engine/playback/sharestore.py` | `destination.cut_shares` of long sounds kept on disk between starts, keyed by the cache file's name, size and time |
| `engine/mic/profiles.py` | the simple sound modes over *Who's listening*: Game, Voice chat, Clean, Advanced. Each is a family of destination modes and picks one from detector `Hint`s (what voicesdk sees); a later per-program list would be one more detector. Stored as `dest["simple"]` beside `dest["mode"]` |
| `engine/mic/voicesdk.py` | which *Who's listening* mode suits: first the program recording what others hear (`Listeners`: your mic on the mic route, plus the virtual cable's far end; Discord, TeamSpeak and Mumble by name, a game by its files), else the voice engine of the game in front, from the voice libraries in its install folder (the exe path is read with the least access Windows has; nothing touches the game). A suggestion, switched to by itself only when the picker's box says so |
| `engine/mic/cableremove.py` | the Setup tab's *Remove the virtual cable* (offered once straight into the mic works): runs VB-Audio's own setup program from Program Files with `-u -h`, as admin; a failure comes back as one of `FAILS` and what to tell the user; other kinds of cable are left alone |
| `engine/mic/cableformat.py` | reads both ends of the virtual cable's Windows format and sets them to 48 kHz, so the cable passes sound through unconverted |

### Voice processing

| file | what it does |
|---|---|
| `engine/dsp/voicefx/builtin/advanced.py` | optional three-band parametric equalizer and voice blend/output (its settings; the C++ aligns the original with the effects' latency before blending) |
| `engine/dsp/voicefx/` | the voice-effect chain and the built-in effects (pitch, robot, radio, …); `backdrop.py` makes the Background's loops; `cleanmic.py` is Clean mic, RNNoise run first on every mic block (its `rnnoise.dll` from `tools/buildtools/fetch_rnnoise.py`; without it Clean mic isn't offered); `deepfilter.py` is its Strong, DeepFilterNet's plugin DLL downloaded on first use and run on a thread of its own (a copy of the DLL per plugin: two in one DLL crash) |
| `engine/dsp/voicefx/critters.py` | the real calls the animal voices play (meows, barks, bleats, quacks, oinks, baas, moos), and the Fart and Drum kit voices' farts and drums: CC0 recordings pinned by URL and SHA-256, downloaded in the background the first time (`fetch`), cut into single calls and kept in the cache (`calls`) |
| `engine/dsp/voicefx/builtin/` | the built-in effects, one family to a module: `pitch.py` (pitch, pitch wave, pitch slide, pitch hop, harmony, growl), `synth.py` (robot, singing monk, ring modulator), `animals.py` (cat, dog, goat, duck, pig, sheep, cow, and farm: all five), `syllables.py` (critter chatter, fart, drum kit), `tunes.py` (whistle, kazoo), `tone.py` (compressor, tone, radio, distortion, shout, helmet), `glitch.py`, `retro.py` (bit crusher), `modulation.py` (chorus, flanger, wobble), `space.py` (echo, reverb and the Effects pop-up's copies), `background.py`, `polish.py`: each effect's name, settings and downloads. Their sound is made in C++ (`engine/native/engine/obvoice.cpp`): an effect's `run()` is its C++ twin's (`engine/dsp/voicefx/native.py`), and `VoiceChain.render` runs a whole voice over a clip as one C++ chain (`native.render`). `parts.py` holds the designs they share, `presets.py` the built-in voices, `texts.py` their translated names. `__init__.py` imports them in the order they run (registration order is chain order) |
| `engine/dsp/voicefx/native.py` | the voice changer's effects in C++ (`obvoice.cpp` in `engine/native/engine/`, built into the native engine's DLL): every built-in effect (Compressor, Tone, Radio, Distortion, Echo, Reverb, Chorus, Pitch with Autotune, the Parametric equalizer, Voice blend & output, Wobble, Flanger, Wah-wah, Helmet, Shout blowout, Bit crusher, Glitch, Ring modulator, Monster growl, Studio polish, Robot, Singing monk, Harmony, the animals, Fart, Critter chatter, Drum kit, the tunes and Background) and the Effects pop-up's copies. A built-in effect's `run()` is its C++ twin's (`twin_of`, made on first use; Python's lock let go), and `render` runs a whole voice over a clip as one C++ chain (`ob_vc_render`: the computer voice's lines, previews); what one plays that Python made (recorded calls, drums, background loops) is handed over as pointers and kept alive here a while after it's replaced. When every effect of your voice has one (mixed-in voices included: sub-chains of the pump's chain), the native mic pump runs a chain of its own (`ob_mp_voice`) and makes your voice without waiting for Python; Clean mic and the AI voice stay Python's late-tolerant insert. `tests/engine/test_nativevoice.py` holds each to saved outputs (`tests/golden/nativevoice.json`, made when the C++ still matched the Python it replaced); without the DLL no voice effect runs (and no sound plays). |
| `engine/dsp/voicefx/layers.py` | voices mixed in on top of yours (Edit voice's Mix in a voice) and the order your effects run in: one `layers` entry in a voice's effects; each layer runs as a chain of its own after your effects, blended by its amount and lined up for its delay. Versions without it drop the entry |
| `engine/dsp/voicefx/linehelper.py` | the computer voice's lines through the voice changer in a helper process that stays while lines keep coming, so a line never fights the audio for the GIL; what it can't do renders in the app |

### Saved voices

| file | what it does |
|---|---|
| `soundboard/voices/savedvoices.py` | the voice changer's saved voices and their bin, in `%APPDATA%\OnionBoard\voices.json` (not the config, so older versions can't drop them), and their share codes (`OB1-…`: name + effect numbers, checked and clamped on import; the packing every code uses) |
| `soundboard/voices/voicesetups.py` | voice setups (a voice changer voice, an AI voice and a language under one name), in `%APPDATA%\OnionBoard\voice-setups.json` |
| `soundboard/voices/livesetup.py` | a voice setup from Live controls on a live stream (the radio, a captured program): its voice changer at once, its AI voice once its helper is ready |

### Speech and training

Sorted by what the file does: `voices/` is the computer voices, `realtime/` live speech and translation, `ai/` the AI voices.

| file | what it does |
|---|---|
| `soundboard/speech/voices/` | Windows text-to-speech (`tts.py`: a hidden PowerShell, else the app's own `--speech-helper` process, `sapidirect.py`), custom voices — local TTS servers, TTS programs, Piper packs (`customvoices.py`), the Piper language voices (`piper.py`), the Piper and Kokoro voices to download from this project's `piper-voices` and `kokoro-voices` releases (`voicecatalog.py`, built by `tools/buildtools/make_piper_voices.py` and `make_kokoro_voices.py`) and one-click Windows voice installs (`winvoices.py`) |
| `soundboard/speech/voices/pocketttsvoices.py` | clip voices: making one from a clip (read, made 24 kHz mono, turned into a voice by the add-on's engine; the clip isn't kept), listing and removing them (`%APPDATA%\OnionBoard\voices\pocket-tts\`), and `ClipReader`, the pipe to the add-on's `engine.py` (`VoiceSet` reads lines with it, ids `pockettts:<name>`) |
| `soundboard/speech/realtime/` | the live voice-to-speech client (`live.py`, `service.py`, `protocol.py`), translation model downloads (`translation.py`), and which language you speak and the speech model that hears it (`spoken.py`) |
| `soundboard/speech/ai/aivoice.py` | AI voices in the mic chain: `VoiceSource` (`VoiceChain.source`: talk gate with pre-roll, jitter buffer, the backup voice if the helper stalls) and `AiVoiceController` (starts the helper: a `ServiceHost` with audio coming back) |
| `soundboard/speech/ai/soundvoice.py` | a sound said in an AI voice: runs the clip once through the AI voices helper (off the UI thread) and lines it back up |
| `soundboard/speech/ai/clipvoices.py` | Voice from a clip: your clips (one voice each, kept only with the "I own this voice or have permission" tick, never leaving the PC) and a sound said in one of them through the `clip-voices` helper, a hidden process per sound. `soundvoice.render` sends `clip:` voices here |
| `soundboard/speech/ai/voicetrainer.py` | My trained voices without the UI: the PC's NVIDIA card (`nvidia-smi`), cleaning a clip down to its speech, a voice being trained (`Job`, `%APPDATA%\OnionBoard\voice-training\<id>\`), running the add-on's `train.py` at below-normal priority (`Run`), and adding the finished voice to your imported voices (`aivoiceimport`: its model made by the AI voices add-on's `tools/import_model.py`) |
| `soundboard/speech/ai/aivoicelist.py` | the AI voices to pick from: the built-in list (same as the add-on's `voices.json`), writing it and your own voices into the installed add-on (`sync`, so old downloads get new voices), and your own voices' file and bin (`%APPDATA%\OnionBoard\ai-voices.json`) |
| `soundboard/speech/ai/aivoiceimport.py` | Import a model, without the UI: checks a dropped file (`inspect`), runs the voice-import add-on hidden at low priority to convert a beatrice-trainer checkpoint (`run_import`, one voice per speaker, then the helper's self-test), and the imported voices' list and models (`%APPDATA%\OnionBoard\ai-voice-imports.json`, `ai-voice-models\imp-…`; delete with Undo) |
| `soundboard/speech/ai/rvcvoices.py` | Imported RVC voices, for sounds only: the first-time setup (`setup`: pip, then `convert.py --download-rvc`), `run_import` (`convert.py --rvc`, then `rvc.py --self-test`), their own list (`rvc-voices.json`, ids `rvc-…`, models in `ai-voice-models\rvc-…`) and `render` (a sound said with `rvc.py --say`, used by `soundvoice`) |
| `soundboard/speech/ai/aipreview.py` | *Hear it*: a Windows voice says a line, the add-on's converter turns it into the voice offline (its own Python, `-c`), kept for the run |
| `soundboard/speech/ai/resample.py` | a streaming resampler for the AI voice with a steady output and almost no delay (soxr's good-quality streams hand theirs out in ~30 ms lumps) |

### Sound library

The shared sound library, not the Sounds tab (that is `features/sounds/`). Sorted by what the file does: `decode/` reads and decodes audio, `soundfiles/` is the library's own files and what is recorded in them, `storage/` is the cache and the room on disk, `clips/` the clip editor's buffer and the saved clips, `boards/` categories, packs and pad pictures and videos. `library`, `paths`, `config`, `saving` and `linkids` stay at the top: they are imported all over the app.

| file | what it does |
|---|---|
| `soundboard/sounds/library.py` | the sound library's names in one place (`library.Config`, `library.load_sound`, ...): the code is in the modules below; setting a name here (a test's temporary folder) sets it where that code reads it |
| `soundboard/sounds/paths.py` | where the library keeps its files: `APP_DIR` (`%APPDATA%\OnionBoard`) and the sounds, cache, pad pictures and `config.json` in it, read as `paths.X` when used so they can be pointed elsewhere; the sounds folder is the one `library-folder.txt` names when one was picked |
| `soundboard/sounds/config.py` | the settings (`Config`) and each sound's (`SoundMeta`): defaults, what a saved value may be (`clean_setting`), loading `config.json` (backups, salvage, older and newer versions, the move from `%APPDATA%\Soundboard`) |
| `soundboard/sounds/latesave.py` | small lists (`videos.json`, your clip voices) saved from any thread without a wait: one Windows refuses is kept in memory, read from there, and written by a thread or as the app closes |
| `soundboard/sounds/saving.py` | writing `config.json` atomically with rotated backups and the `privacy.json` copy, on a background thread (`Saver`) so a slow disk never freezes the window; on a full disk unpacked audio and old backups make room for it |
| `soundboard/sounds/linkids.py` | Playback IDs for playing and previewing links |
| `soundboard/sounds/decode/levels.py` | int16 / float32 audio, loudness levelling (`level_gain`), waveform peaks, trimming the silence off a recording |
| `soundboard/sounds/decode/stream.py` | long sounds played straight from their own files (`open_stream`, `Streamed`): one decoder thread fills a few seconds around where each plays, a second at a time, the audio thread reads without waiting (a second not decoded yet: the song stands still, silent, and goes on from there once it's in, `paged_wait` in `obengine.cpp`), a press decodes the first second; trim, joined splices, tape speed, EQ and boost are made as it decodes, matching `soundfx.render`. `Streamed` reads like an array for everything else (a slice is a lazy window) |
| `soundboard/sounds/decode/sfread.py` | `SoundReader`: a sound file read in pieces, or from a seek, exactly as one read of it gives (soundfile's own seeks left silent holes in MP3s); use it, not `sf.SoundFile`, to read a sound in pieces. `in_blocks` reads it through a `BlockFile`, 512 KB at a time and a block ahead: a song as it plays, so a busy drive doesn't cut it out |
| `soundboard/sounds/decode/decoding.py` | decoding (bounded to 2 h; sounds over a minute read a second at a time), loading a sound as it plays (`load_sound`: a long one as a stream from its file, the rest from the cache), and writing the library's own copies (MP3 or FLAC); a long import is measured as it's read and leaves only its waveform in the cache |
| `soundboard/sounds/soundfiles/sourceinfo.py` | where a sound added from a web link came from: link, channel, upload date, length and views picked from the download's own yt-dlp reply, kept as `SoundMeta.source` and in the tags of its audio file (versions before this one wrote a text file next to it, which still moves and goes with the sound) |
| `soundboard/sounds/soundfiles/origintag.py` | that info inside the sound file itself: reads, writes and removes one tag in MP3, FLAC, OGG, Opus, WAV and AIFF, leaving the audio and every other tag as they are (a new file swapped in, never an edit in place); also gives MP3, WAV and AIFF a cover picture (a download's thumbnail); a file it doesn't know is left alone |
| `soundboard/sounds/soundfiles/files.py` | the sound files in the library's folders: names, imports and clips, duplicating, deleting (to the Recycle Bin) and tidying files from older versions |
| `soundboard/sounds/storage/relocate.py` | Settings > Storage > Sounds folder > Move to another folder…: which folders the library may move to, and the switch-over in one step (`library-folder.txt` names the folder, the sounds name their new files, the settings are saved); a failed save changes nothing |
| `soundboard/sounds/storage/movejobs.py` | moving the sounds' files on a thread, one job at a time: to another folder (renamed on the same drive, copied then switched over and tidied on another) or into the folders the Sounds folder choices give; every job is written down first in `move-jobs.json`, so one the app was closed in carries on, and each can be cancelled or undone |
| `soundboard/sounds/storage/shrink.py` | Shrink sounds I already have: finds the library's own files that the picked Sound quality would save clearly smaller (and the room that frees), re-saves them on a background thread with progress and Cancel, checks each new file plays whole before swapping it in, and sends the old one to the Recycle Bin; at the picked Sound quality, or another MP3 quality given (the full pop-up's small MP3) |
| `soundboard/sounds/storage/edithistory.py` | the log of every saved change to each sound (`%APPDATA%\OnionBoard\edit-history\`), written by the thread that saves the settings: 50 MB for all sounds together, the oldest changes dropped first, only ever on this PC |
| `soundboard/sounds/storage/space.py` | the sound library's space limit (`Config.library_cap_gb`: 1 to 50 GB or none, the default), how much room the library's own files take, and the smallest limit a size fits in |
| `soundboard/sounds/storage/cachefiles.py` | the int16 decoded-audio cache (plus each sound's rendered effects version, `render_cached`), and pruning what no sound uses |
| `soundboard/sounds/storage/cachelimit.py` | which sounds count as long (30 s and up), the 2 GB cap on long sounds' renders, the least lately used to drop, the cache's size |
| `soundboard/sounds/clips/clipshelf.py` | saved clip FLACs and their `index.json` in `%APPDATA%\OnionBoard\clips` (Recordings: `voice-clips`); creation and last-use times, 48-bar waveform `peaks` (drawn on save, `fill_peaks` for older clips), seven-day retention, bulk deletion and restoration; cleanup files go after Undo expires, manual deletions on the next start |
| `soundboard/sounds/clips/clipedit.py` | the clip editor without the window: `LiveBuffer` (the last minute and its waveform, filled on the capture thread) and `Take` (cut, paste, fades, gain, reverse, with undo capped by memory) |
| `soundboard/sounds/clips/combine.py` | several sounds joined into one new sound, each with its own effects, trim, volume and fades |
| `soundboard/sounds/boards/catswitch.py` | Switch category when a program is in front: `Switcher.poll()` (one foreground lookup a second, only while a rule exists; back to the old category when the program closes) |
| `soundboard/sounds/boards/packs.py` | free sound packs: the list (`packs/catalog.json` in this repo, with a built-in copy for offline) of ready-made boards in the backup format, added in one click; each pack's preview zip (`samples`); links packs, fetched from Myinstants into a pack zip on Add (`download_links`) |
| `soundboard/sounds/boards/thumbs.py` | pad pictures: a link's video thumbnail, a file's cover art / first frame (ffmpeg), or a picture you pick or drop on a pad, scaled into `%APPDATA%\OnionBoard\thumbs` |
| `soundboard/sounds/boards/videos.py` | which pads came from a video (an imported video file, or a link added with *Also save the video*), in `videos.json` beside the config; `features/sounds/videowindow.py` is the player's **Video** window, muted and kept in step with the pad's sound |
| `soundboard/sounds/boards/tags.py` | sound categories and their *Category / Sub* subcategories: cleaning typed names, matching the board's spelling, which sounds a Sounds tab view shows |

### Network services

`online/` is sorted by what the code connects to. `network/` is every connection the app makes (the mode, the relay, the activity log, the firewall rule, Tor, the data limits); `youtube/` is link downloads and searches with yt-dlp; `tools/` downloads the programs the app needs later (Tor, FFmpeg, a Python for the add-ons); `services/` talks to one service each (the sound store and its voices, the mic report, AI chat, Twitch).

| file | what it does |
|---|---|
| `soundboard/online/network/net.py` | every outgoing connection (Settings → Privacy & security), its names in one place (`net.urlopen`, `net.allowed`, ...): the code is in the four modules below; setting a name here sets it where that code reads it, and the setting's state is read from where it lives |
| `soundboard/online/network/netconfig.py` | the Connection setting (direct, or a SOCKS5 / HTTP proxy, or Tor) and the per-feature switches and Offline mode, which refuse a switched-off feature's requests before any lookup; the features' names, the proxy address, who is told of a change |
| `soundboard/online/network/netconnect.py` | `connect()`: straight to a site, or through the proxy / Tor with names resolved by the proxy and no fallback to direct; the Test button; cutting off open sockets when the setting changes |
| `soundboard/online/network/nethttp.py` | `urlopen(feature=…)` for urllib: connections through `connect()`, each response counted in the activity list, the shared TLS context, redirects that may not lead into the home network, capped reads |
| `soundboard/online/network/netrelay.py` | a loopback relay (per-launch secret, the feature as its user name) for FFmpeg, yt-dlp, Qt's network managers and child processes, in every mode, and the environment those get (`child_env`, `own_env`) |
| `soundboard/online/network/netlog.py` | Connection → *Network activity*: every connection `net.py` makes or refuses (feature, why: the click or timer that caused it, server, route, result, bytes each way, request lines and TLS where the app can read them), in memory only unless *Keep a history* is on |
| `soundboard/online/network/netcategory.py` | whether Windows calls the network an address is on Public / Private / Domain (Network List Manager over COM, no admin), so the phone remote never listens on a café's Wi-Fi |
| `soundboard/online/network/tailscale.py` | this PC's address on the user's own Tailscale network, read off Tailscale's adapter, for the phone remote off the Wi-Fi and the control API from other devices |
| `soundboard/online/network/firewall.py` | Windows Firewall rules for remote add-ons: Onion Board runs itself as admin (`--firewall-rule NAME PORT`, handled in `main.py`) so Windows' prompt names it |
| `soundboard/online/network/tor.py` | the app's own Tor (Connection → *Tor*): starts `tor.exe` only when needed, writes its torrc in `%APPDATA%\OnionBoard\tor`, ties it to the app with a job object, speaks its control port (cookie auth, bootstrap progress, `NEWNYM`) and hands `net.py` its SOCKS port once connected; optional Snowflake / obfs4 bridges |
| `soundboard/online/network/quality.py` | Settings > Data & quality: download size, keeping the video, the radio's bitrate cap and patience, and web search extras (low data mode) |
| `soundboard/online/youtube/ytdl.py` | yt-dlp for the link bar and web search, its names in one place (`ytdl.download_audio`, `ytdl.search`, ...): the code is in the four modules below; setting a name here (a test's stand-in) sets it where that code reads it |
| `soundboard/online/youtube/ytsites.py` | what ytdl's parts share: the sites and their switches (`site_of`, `site_allowed`), the errors, the lock that keeps a new yt-dlp from being swapped in mid-download, a search result (`Result`), and trying again when a site turns Tor away |
| `soundboard/online/youtube/ytupdate.py` | updating yt-dlp on request and by itself (on by default): only versions listed in `pins/yt-dlp.json`, which `tools/pinbump/ytdlp.py` adds after checking their PyPI attestations; wheels checked against the list's SHA-256 into `%APPDATA%`, loaded ahead of the bundled copy by an import hook; Force update, Reinstall, the daily check |
| `soundboard/online/youtube/ytfetch.py` | downloading one link's audio (yt-dlp in its helper process, or a Myinstants file directly), looking a link up, yt-dlp's options and its errors in plain words, keeping the video |
| `soundboard/online/youtube/ytsearch.py` | web search: YouTube / SoundCloud through yt-dlp, Myinstants' search page |
| `soundboard/online/youtube/jsengine.py` | the JavaScript engine yt-dlp gets for YouTube's player challenge: Deno, Node or Bun if installed and new enough, else the bundled QuickJS (`tools/buildtools/fetch_qjs.py`); none is fine |
| `soundboard/online/youtube/ytworker.py` | yt-dlp's look-ups and downloads in a helper process, so its long GIL-holding parsing never makes a sound stutter |
| `soundboard/online/tools/torget.py` | *Get Tor* (Settings, and the installer's Tor box via `OnionBoard.exe --get-tor`): downloads the Tor Expert Bundle through `net.urlopen`, checks its pinned SHA-256 and unpacks only tor.exe, lyrebird, pt_config.json and the licences into `%APPDATA%\OnionBoard\tor\bin` (the app doesn't ship Tor) |
| `soundboard/online/tools/ffmpegget.py` | *Get FFmpeg* (Settings > Data & quality): runs the installer's own install (the `Gyan.FFmpeg.Essentials` package through `winget`) so M4A, AAC and video files can be played and added without re-running the installer; the app doesn't ship FFmpeg |
| `soundboard/online/tools/pyget.py` | a Python for the add-ons that run in their own environment (live voice, AI voices): the PC's own 3.12, 3.13 or 3.14 when it has one, else python.org's build (its nuget.org package, SHA-256 pinned) unpacked into the add-on's own `.python` folder, which goes with the add-on; the app doesn't ship Python |
| `soundboard/online/services/sites.py` | Community's other sites: Myinstants' charts and search, Freesound's CC0 sounds (through Openverse) and SoundBible's public domain and CC BY ones |
| `soundboard/online/services/store.py` | the sound store (Store tab): the list, fetching a sound, votes, reports and uploads, talking to the project's own server |
| `soundboard/online/services/storevoices.py` | the Store's community voices: packing your voice changer voices, AI voices and voice combos to share (settings only), checking every voice from the store again, taking one into your own lists, its *Hear it* sample, and share codes for any of them (`OB2-…`, read back through the same checks; old `OB1-…` voice codes still read) |
| `soundboard/online/services/messages.py` | sends *Send feedback* and *Report a problem* to the count's server, and puts together the log a report can carry |
| `soundboard/online/services/micreport.py` | sends that log by itself when a mic effect set-up fails (the count's switch and Offline mode stop it; names of people and PCs taken out) |
| `soundboard/online/services/twitch.py` | Settings → Remote's *Connect Twitch*: signing in with Twitch's device code, refreshing the token, and the Helix calls (who signed in, channel point rewards, EventSub subscriptions, a chat reply); blocking, through `net` (feature `twitch`) |

### Hotkeys and remote control

`api/` is the local control API and its streamer endpoints, `hotkeys/` the global hotkeys, MIDI pads and games run as admin.

| file | what it does |
|---|---|
| `soundboard/control/api/remote.py` | opt-in local control API for Stream Deck / scripts: HTTP on `127.0.0.1`, token-guarded, answered on the UI thread (the endpoints, the server, `RemoteControl`, `apply`). With `lan=True` it's the server "remote" add-ons (Onion Pocket) get: local-network peers only, wrong keys locked out, never on a network Windows calls Public. It re-exports the app side below, so older imports keep working |
| `soundboard/control/api/remotedispatch.py` | the control API's app side: `dispatch` carries out one request on the window (sounds, status, the play queue, key pictures) and hands the tabs' requests to `remotetabs.py` |
| `soundboard/control/api/remotetabs.py` | the control API's requests for the tabs: the Voice tab, live speed / pitch / effects, Who's listening, the Apps tab, My voice combos, the mic gate and the radio |
| `soundboard/control/api/remoteparams.py` | the control API's helpers for a request's values: `on=` switches, numbers, volume boxes, finding a sound or category by name |
| `soundboard/control/api/remoteprompt.py` | the control API's AI setup prompt (`setup_prompt`): what to paste into an AI assistant so it can set up a Stream Deck, Streamer.bot, Touch Portal… |
| `soundboard/control/api/keyimage.py` | a pad drawn as a Stream Deck key with the board's own card (`Pad`: theme, picture, name, hotkey, length) for `/api/key_image`, and the `look` tag that says when it changed |
| `soundboard/control/api/twitchlink.py` | the live Twitch link (`MainWindow.twitch`): the sign-in's steps, then the EventSub socket (`QWebSocket` through the relay), its keepalive, moves and reconnects; events go to `streamapi` (chat lines to the chat commands with the reply posted back, the rest to the alerts) |
| `soundboard/control/api/streamapi.py` | the control API's streamer endpoints: chat commands (`/api/chat`, with who may, cooldowns and blocked words), alerts and donations (`/api/event`: reads Twitch EventSub, StreamElements, Streamlabs and Ko-fi JSON too; what each type does is set with `/api/alerts`, a channel point rule may name its reward) and the feed of what they did; never connects anywhere itself (`twitchlink` brings Twitch's events) |
| `soundboard/control/hotkeys/adminfront.py` | games run as admin: notices a full-screen admin window in front (Windows keeps its keys from the board) so the hotkeys can say why they're quiet and offer *Restart as admin* (`ui/window/hotkeycontrol.py`); starts the board again through Windows' admin prompt |
| `soundboard/control/hotkeys/winkeys.py` | global hotkeys (`RegisterHotKey`, raw input, or watching the key when another program has it; and when each is let go, for hold-to-play) and key presses (`SendInput`), no hooks |
| `soundboard/control/hotkeys/pads.py` | gamepads as hotkeys (`pad:view+rb`): XInput, and winmm for the rest, read on a thread that only runs while one is wanted; names, pairs, plugging in and out |
| `soundboard/control/hotkeys/midi.py` | MIDI pad controllers as hotkeys (`midi:note 36:LPD8`): a device opened only while a hotkey uses it, busy / unplugged devices retried, the ones that won't open said |
| `soundboard/control/hotkeys/winmidi.py` | Windows' MIDI input (winmm over ctypes), and the `--midi-helper` process that opens the pads once Windows' MIDI service has restarted (setting up the mic does that): the app's own session with it is gone until the app restarts |

### Application services

`core/` keeps `app.py` and a few small shared helpers at its top and sorts the rest by what it does: `startup/` (the first seconds of a launch), `runtime/` (plumbing of the running process), `diagnostics/` (logs, errors in plain words, freeze and exit notes), `reports/` (the anonymous usage count), `upkeep/` (updates, the installer's mark, uninstall and clean-up), `userdata/` (backup, start over, recently deleted) and `community/` (achievements, the enjoy rating, feedback and invite links).

| file | what it does |
|---|---|
| `soundboard/core/app.py` | entry point: log file, crash hooks, runtime tuning, single instance, the window |
| `soundboard/core/assets.py` | Shared base folder for source and bundled assets |
| `soundboard/core/profile.py` | the profile folder: `%APPDATA%\OnionBoard`, `OnionBoard-dev` for a source copy in the temp folder (a throwaway worktree), or `ONIONBOARD_PROFILE_DIR`. Small, so `bootmark.py` and the splash read it before the sound library loads |
| `soundboard/core/tips.py` | is a game (or anything filling a monitor) in front? The top bars and the tours wait until it isn't |
| `soundboard/core/jobprogress.py` | one download job's progress as one bar that only goes forward: looking the link up, the download (in parts too) and converting are stretches of it; `batch()` for the download bar's whole list |
| `soundboard/core/langnames.py`, `langnames_data.py` | language names in the app's language for the *Speak in* list; the data file is generated from Unicode CLDR by `tools/buildtools/make_langnames.py` (don't edit it) |
| `soundboard/core/startup/earlystart.py` | the loading screen from main.py, right after the start-up breadcrumb and before app.py's heavy imports: takes the single-instance lock first (a second launch shows nothing), then the language, interface size, QApplication and Bun; app.main() reuses them |
| `soundboard/core/startup/bootmark.py` | the start-up breadcrumb: main.py leaves `starting.txt` (version + pid, then how far the start got: `stage()`, and a Python error that ended it: `failed()`) before the heavy imports, and app.py removes it once `running.txt` is written; a crash report applog.py saves before that removes it too (that report is the trace, counted as `error/`). One still there at the next start means the last run died during start-up, counted as `startup-failed/<version>` (usage.py); also `startup-stall.txt`: from the loading screen until the window is up, faulthandler writes every thread's stack in it every 10 s (`watch_stall` / `stop_stall`), so a slow start says where it waited (one older than the failed start is another start's, and ignored). A closed-by-setup start leaves none: the installer takes `starting.txt` away |
| `soundboard/core/startup/brokenstart.py` | a start that can't load one of the app's own files (a virus scanner holding, hiding or removing it right after an install): main.py tries the import again for up to 8 s (`try_again`), then a Windows box in the user's language says to install it again, and OK opens the download page (`explain`). `file_state` says in one word what was up with the file. No Qt: that may be what's missing |
| `soundboard/core/startup/prewarm.py` | reads the files every start needs (the exe, Qt, numpy, ...) whole and in order into Windows' cache, ahead of the imports that would read them in ~2,000 scattered pieces: first thing in main.py, and at the end of an install |
| `soundboard/core/startup/sessionend.py` | a window that's never shown, for a start into the tray: Windows asks windows before it signs out or an installer closes the app, and without one it just ended the app |
| `soundboard/core/startup/singleinstance.py` | named mutex + local socket so a second launch just raises the first |
| `soundboard/core/startup/autostart.py` | *Start with Windows*: the per-user `Run` registry value (`--tray` starts it hidden) |
| `soundboard/core/runtime/pollthread.py` | one thread kept for a timer's repeated look-up (Windows' default output, Discord's settings), so the UI never waits in Thread.start for a new one each time; one Windows refuses (no memory) is reported and tried again at the window's next tick (`refused` / `try_again`) |
| `soundboard/core/runtime/quitclock.py` | the one time limit a quit's polite waits share (Tor, the radio, a sound device, helpers that won't end): `left(5.0)` is 5 s as usual, but while quitting never more than what's left of `QUIT_S`. Waits that keep the user's files or settings whole don't use it |
| `soundboard/core/runtime/threadnames.py` | what every Thread.start goes through: each thread's name given to Windows too (SetThreadDescription), so profilers and crash dumps tell the threads apart, and no wait for the new thread on the window's thread (Windows runs no new thread while a DLL loads) |
| `soundboard/core/runtime/latercalls.py` | lets go of a `QTimer.singleShot(0, owner, function)` whose owner is deleted first: PySide 6.11 kept the function, and a closed window's parts with it, for good |
| `soundboard/core/runtime/keepram.py` | locks what the app has in RAM there (up to 160 MB), so Windows can't move it out to a slow disk, where the window then stood still for seconds; started on a PC that's already full, only what Windows left of it |
| `soundboard/core/runtime/overridepin.py` | keeps every Python override of a Qt method alive: in PySide 6.11 one exception inside a Qt callback can free another class's override, and the next call runs freed memory |
| `soundboard/core/runtime/uigc.py` | Python's garbage collection on the UI thread only: a collection on another thread could free a Qt object with a running timer there and crash the app |
| `soundboard/core/runtime/helperexe.py` | how the app starts its own helpers (YouTube downloads, slow renders, the computer voice's lines): in a build each runs as its own small named launcher (`OnionBoardDownloads.exe`, ...) that loads the app from a copy of the exe beside it (`OnionBoardDownloads.pkg`; both made by `tools/buildtools/helper_exes.py`, the copy stored once by the installer), so Task Manager shows them by name; from source, Python with `main.py` |
| `soundboard/core/diagnostics/applog.py` | rotating log in `%APPDATA%\OnionBoard\onionboard.log`, written on its own thread (a log line never waits for the disk); unhandled exceptions (any thread) and Qt warnings land there; each distinct crash is saved, scrubbed of personal paths, to `crash-reports\` with no window (the usage count sends its type and line a minute later, `on_problem()`; Settings → About lists this run's, `recent()`); only one that stops the app starting shows the dialog. `report()` does the same for an error code caught but didn't expect. The PC's situation (disk full, a file in use, access denied, no memory, network down) is said in plain words instead, with no report saved. *Keep an app log* off (config `app_log`): memory only, the last lines kept for crash reports |
| `soundboard/core/diagnostics/errors.py` | other libraries' errors (yt-dlp, libsndfile, PortAudio, Windows, network) in plain words, minus their "report this to us" lines and command-line tips; the original stays in the log and in the report. Ones the user can't fix get a *Report it* link/button: a pre-filled issue on this repo, opened in the browser |
| `soundboard/core/diagnostics/hangwatch.py` | notes down a frozen window: if the UI thread stops answering for 5 s, its stack goes into the log and a report beside the crash reports, with every thread's CPU use over 0.5 s (`cpu_times`) and, once it answers again, how long it lasted (`applog.note_freeze_end`; nothing shown or sent) |
| `soundboard/core/diagnostics/pcsleep.py` | tells a freeze from an app Windows had stopped: Windows' notices that the PC sleeps or wakes (in Modern Standby it counts as awake, with every thread of the app stopped), and `RunCheck`, whether anything in the app ran while its Python stood still |
| `soundboard/core/diagnostics/nativewhere.py` | the names of the Windows or Qt files a stuck window is in, for a freeze report (`modules_of`: a copy of the top of its stack, looked through for return addresses); another program's file is only `other` |
| `soundboard/core/diagnostics/exitwatch.py` | a black box for the next start: `last-run.json` (heartbeat every 30 s, window stuck or not and our own frames that led there (`stuck_stack`, sent as `stack`), a quit started, the run's ID so the next start counts its unsent reports as its own: `usagereports.set_last_run`) and `native-crash.txt` (faulthandler's stacks on a native crash) and `qt-fatal.txt` (`note_qt_fatal`, from applog's Qt message handler: what Qt said before a `qFatal` ended the app with a fast-fail, its thread and our frames; sent as `qt_fatal`/`qt_thread`/`qt_where`), and win/screenkeep's counts at every heartbeat and at a `qFatal` (`screen_keep`/`screen_held`/`screen_stood_in`/`screen_monitors`/`screen_change_s`), the memory Windows had left for the app at the last heartbeat and at worst (`left_mb`/`left_low_mb`/`app_mb`: with none, Qt crashes) and the app's GDI and USER objects (`gdi_objects`/`user_objects`, 10,000 of each at most), all read again at a `qFatal` (`memory_now`), with the size of a drawing buffer Qt couldn't get (`buffer_w`/`buffer_h`), how many of Discord's tables were decoded or couldn't be (`reading_table`, `bad_table`: `discord_tables`/`discord_bad`/`discord_kb`, on a native crash), whether the PC itself is in trouble (a native crash only: other programs' files loaded in the app at the last heartbeat, `other_dlls` from `nativewhere.others`, and `pc_attrs`' `pc_crashes`/`pc_crashed_apps`/`pc_blue_screens`/`pc_hw_errors` from Windows' logs), where in the DLL Windows says it crashed (`offset`), for a Not Responding exit what Windows' event adds (`hang_type`, and `silent_s`: the seconds since the last heartbeat, so over 30 the whole app stood still, not the window alone), armed `arm_early` (app.py, before the window) and again at `start()`, emptied at a clean quit. `python-fatal.txt` is the C library's error stream (`_c_stderr`, a windowed app has none), where Python writes a "Fatal Python error" before it aborts with nothing in Windows' log. A power cut leaves `last-run.json` blank: `_lost_box` goes by the files' times then. `last-told.txt` is the ID of the last run explained: a `last-run.json` that couldn't be replaced since isn't told again (`box`: `old`). After an unclean exit `check_last` reads them plus Windows' Application log (wevtutil, this run's pid) and says why (`native-crash`, `windows-error`, `not-responding`, `while-closing`, `frozen`, `pc-restarted`, `ended`, the last with what is known: `ended_attrs`' `crash_log`/`box`/`exited`, and how and by what it was opened, `diagnostics/openedby.py`): in the usage event and a report in `crash-reports\` (not counted again as an error) |
| `soundboard/core/diagnostics/openedby.py` | how this copy was opened (into the tray, by Windows after it ended, as usual) and by what kind of program, as fixed words: kept in `last-run.json` for a run that ends with no trace |
| `soundboard/core/diagnostics/debugrun.py` | a debug run (`ONIONBOARD_DEBUG=1`; an installed copy also needs `ONIONBOARD_DEBUG_FROZEN=1`): `onionboard-debug.log` beside the normal log (3 × 20 MB), the app's loggers at DEBUG, every click / key / slider / tab switch (an event filter on the app), and the engine's look where a sound really is a second after each seek. Without the variable: no handler, no filter, `ON` stays False |
| `soundboard/core/diagnostics/procdetail.py` | for a debug run's resource monitor: every thread of the app by name (Python's, else the name its code gave it or the DLL it starts in) with its CPU time, the helper programs it started with their RAM and CPU, its DLLs, disk bytes and handle / GDI / USER counts (Windows; a worker thread only). `gui_objects` alone also runs for crash reports |
| `soundboard/core/diagnostics/qtsaid.py` | what one of Qt's own messages was about, as one fixed word from a list (never its text), and the line of ours that was running; the ones known to be harmless are logged as info |
| `soundboard/core/reports/usage.py` | the anonymous usage count (*Count me in*, feature `usage_stats`): a daily "still here" to the project's count server with the version and a tag made from a random `stats_id`, a one-off first start (with the installer's *Where did you hear about Onion Board?* answer, tidied by `heard_tag`) and *Update now*; with the daily one the tabs opened (`stats_tabs`) and `about()`: age, route, sound and play buckets, language and the `FEATURES` used (`used()` → `stats_used`, kept at quit by `remember`); a new install's first `STEPS` once each (`step()`; `settle` marks them done for copies counted before); problem counts soon after a start (`crash/` `error/` `freeze/` per new report in `crash-reports\`, plus the error type and the deepest `soundboard/…py:line` of its stack (`_report_event`; never the message; a freeze also its caller, the library call it was stuck in, how long it lasted and who was busy: `_freeze_tag`), past `stats_problems_seen`, `unclean-exit/<version>/<why>` when `running.txt` was left by a run that never reached `mark_stopped`; the why from `exitwatch.py`), `startup-failed/<version>` (with the native stacks or Windows' error) when `bootmark.py`'s `starting.txt` was left by a run that died during start-up, and `warned/<version>/<type>@<soundboard/…py:line>` (`warned()`, from `errors.warn`/`html`, or `warned_at()` for the mic effect's admin step raising, read back from its log by `directmic.raised_why`) for a reportable problem the app handled and showed itself, and `failed/<version>/<what>/<detail>` (`failed()`, `FAILED`) for a failure whose fixed reason was only "other" or "timed out": the type and place from `error_detail`, a number or `timeout_kind`'s word); installed copies only, never from source. `--usage-count on/off` is the installer's box, `--uninstall-count` the uninstaller's `uninstall/<version>` |
| `soundboard/core/reports/usagenames.py` | every name the usage count may send: the tabs, `FEATURES`, the download and mic-effect failure reasons, the first `STEPS`, the routes, the Improve picks, the language and Twitch login patterns (`usage` re-exports them) |
| `soundboard/core/reports/usagelog.py` | the app's own warnings and errors as usage count events: a logging handler on the root logger counts WARNING and up by place, with no lock and never reading a message (`log.warning` / `log.error`: logger, our own file, line and function, error type and stack; one of Qt's messages its word from `qtsaid`; anything else outside our code only its logger's name), at most `MAX_PLACES` a run, each with the app's `ctx` as it was then (a `MemoryError` also with the memory left); `flush` hands them to `usage.note`, `run.start` waits with them, `ended` adds `run.end` at a clean quit. A line whose problem already counts another way carries `applog.COUNTED` or is left out by `_covered` |
| `soundboard/core/reports/usagetags.py` | the usage count's words, pure functions that send nothing (usage.py re-exports them): `user_tag` (the hashed `ref`), `heard_tag` (the installer's answer, `HEARD`), `other_tag` (typed words, dashed, with addresses and numbers dropped), `download_site` (`DL_SITES`), the rough buckets (`bucket`, `age_bucket`, `open_bucket`, `download_bucket`, `launch_bucket`, `ach_bucket`, `score_bucket`), `os_tag`, `theme_tag` and `ach_tag` |
| `soundboard/core/reports/usageevents.py` | the usage count's message: `event` (name, level, rounded time, count, fields), `place` (our own frames as fields), `merged`, `message`; pure |
| `soundboard/core/reports/usagetrace.py` | whole stacks for the usage count's problem events, read out without sending: `exc_trace` (a caught exception: every frame outermost first, ours as `soundboard/…py:line:func`, a library's as `module:line:func`, outside the install `<outside>`; the thread; up to `MAX_CHAIN` causes or contexts as linked stacks), `text_attrs` (the same from a saved report's printed stack), `cut` (32 frames at most), `thread_tag` |
| `soundboard/core/reports/usagereports.py` | the usage count's problem events, read out without sending (usage.py re-exports them): `problems` (each new report in `crash-reports\` as `_report_event`: the kind, version, error type and our own `soundboard/…py:line`, a freeze's `_freeze_tag`), `mark_running` / `mark_stopped` (`running.txt`, for `unclean-exit/`), `startup_failed` (never blank: the breadcrumb's error or stage, else `no-trace`), a report with no header (cut short) isn't counted and one whose error can't be read is `Unparsed`, and `_tb_where` for `warned()` |
| `soundboard/core/upkeep/updates.py` | "is there a newer version?" (GitHub Releases, every hour; an "Urgent: …" line in the notes gets a banner) and the self-update: downloads the release's installer, checks its SHA-256, runs it silently and reopens the app |
| `soundboard/core/upkeep/installmark.py` | is the installer replacing the files right now: `tools/packaging/installer/OnionBoard.iss` leaves `installing.txt` beside the exe from `ssInstall` until it opens the app again, and main.py quits quietly on a normal start while it's there (before importing anything else of the app; only `os`, `sys`, `time`). Also `ONE_OFF`, the installer's and other one-off commands that still run |
| `soundboard/core/upkeep/uninstallclean.py` | the uninstaller's tidy-up of what's outside the app's folder (`OnionBoard.exe --uninstall-cleanup [--data]`): Onion Pocket's firewall rule, and on the user's Yes their `%APPDATA%\OnionBoard` (to the Recycle Bin) and `ProgramData\OnionBoard`; one admin prompt, only when one of those needs it |
| `soundboard/core/upkeep/cleanup.py` | `OnionBoardCleanup.exe`, the separate download (the `cleanup-tool` release) that takes everything of Onion Board off a PC whose uninstall didn't finish: the mic effect off every mic through `directmic`'s own uninstall, the mic helper, the app folder, its Installed apps entry, shortcuts, start-up entry, `ProgramData\OnionBoard`; the user's sounds only if they say so. Built by `tools/buildtools/build_cleanup.py` |
| `soundboard/core/userdata/backup.py` | export / import of the board as a plain zip (JSON + original audio + pictures), sound packs and single sounds; see [BACKUP-FORMAT.md](BACKUP-FORMAT.md) |
| `soundboard/core/userdata/reset.py` | Settings → General → Reset: puts the parts picked (settings, hotkeys, sounds, the bin, programs, devices) back to the start at the next launch, after saving a restore point in `%APPDATA%\OnionBoard\restore-points` that undoes it |
| `soundboard/core/userdata/trash.py` | Recently deleted: removed sounds (files and pad) and forgotten programs, kept 30 days in `%APPDATA%\OnionBoard\deleted` so they can be brought back |
| `soundboard/core/community/achievements.py` | Settings > Achievements' counting, kept on this PC (the usage count sends only which were earned, how many and their score, roughly): `ALL` (each achievement's stat, goal, rarity, hidden), `POINTS` (each rarity's worth: `score()`), counts and sets in `cfg.achievements` fed by `usage.used()` (`EVENTS`), plays, radio stations, Store upvotes, themes, voices, sounds added (`sounds_now`) the voice / apps / radio live time (`live()`) and other time spent with something on (`timed()`: Clean mic, the pitch voices; both added up on the window's usage tick, `_tick_achievements`: no timer of its own), and combined sounds (`combined()`); `on_unlock` feeds the pop-up (`ui/window/notices/achievepop.py`). The page is `features/settings/achievements.py`; its badges are Bun drawn in a scene per achievement by `features/settings/badges.py` (`SCENES`: draw_bunny's props, poses, outfit pieces and rare looks, an icon chip, a backdrop), unless `assets/art/achievement-<id>.png` exists |
| `soundboard/core/community/continents.py` | each country's continent (ISO code), for Seven Seas in `core/community/achievements.py` |
| `soundboard/core/community/enjoy.py` | when *Enjoying Onion Board?* is due: things done in all (sounds played, features used; `enjoy_total`, fed by `usage.open_tick`), first due at a start after `FIRST`, then after `AGAIN` more and `AGAIN_DAYS` days, `ASKS` times at most; never again once they sent words (`enjoy_told`) |
| `soundboard/core/community/feedback.py` | the Discord invite, and the GitHub issue *Report a problem* offers once a report is sent (filled in, opened in the browser) |
| `soundboard/core/community/invite.py` | Invite links: the name rule the onionalien.com/invite/ page and the installer share, and the installer's `invited-by` note for the first start. Nothing is counted or sent |

### Entry point and translations

| file | what it does |
|---|---|
| `soundboard/__main__.py` | `python -m soundboard` |
| `soundboard/i18n.py` | translations: `_()` / `ngettext()` look the English up in the language picked (`assets/lang/<code>.json`) and fall back to it; Windows' language, plural rules, the pseudo-language `xx` and `unwrapped_texts` for layout checks (see [TRANSLATING.md](TRANSLATING.md)); `tools/checks/i18n_extract.py` lists missing / unused texts |

### Add-on manager

| file | what it does |
|---|---|
| `soundboard/addons/modules.py` | finds, loads and installs add-ons in `modules\` (the ones that ship with the app: `modules\` beside a built app, the repo's `addons\` folder in a source checkout): effects, services, translations and the Triggers tab's package (its host interface version checked first); installs a module zip only if it stays in its own folder; at start-up deletes old and half-swapped add-on copies, keeping the newest per add-on and any in use |
| `soundboard/addons/autoupdate.py` | add-ons that install their updates by themselves with the app's start-up update check (*Install updates by themselves*): which installed add-ons have a newer GitHub release (`check`), and installing Onion Pocket's; `UpdateControl._on_addons_update` hands Onion Watch, AI voices, the voice trainer and a language's missing voice to their own Update paths |
| `soundboard/addons/pocketaddon.py` | the Onion Pocket add-on (the Pocket tab's *Get Onion Pocket*, or the first-run guide's Pocket tick): its latest GitHub release, downloading and checking it, installing it, and whether a newer one than the running copy is out (`check_update`, for the *Update Onion Pocket* button; `RemoteAccess.load_remote_addon` swaps it in); any failure is just `None` (`ONIONBOARD_ONION_POCKET_ZIP` uses a local zip instead) |
| `soundboard/addons/addonmarks.py` | which add-on installs (AI voices, speech recognition, a language, Onion Watch, Onion Pocket) were cut off by the app closing: a small file per install in `%APPDATA%\OnionBoard\installing` while it runs (`running`, `marked`), the ones left at the next start (`cut_off`) |
| `soundboard/addons/pockettts.py` | the optional Pocket TTS add-on (voices from a clip): its `pocket-tts` GitHub release, downloading and checking it, installing it into `%APPDATA%\OnionBoard\modules` and removing it (`ONIONBOARD_POCKET_TTS_ZIP` uses a local zip instead). Not shipped with the app or its installer |
| `soundboard/addons/aiaddon.py` | the optional AI voices add-on: its `ai-voices` GitHub release, downloading and checking it, installing and removing it (`ONIONBOARD_AI_VOICES_ZIP` uses a local zip instead). Not shipped with the app or its installer |
| `soundboard/addons/traineraddon.py` | the optional voice trainer add-on (My trained voices): its `voice-trainer` GitHub release, downloading, installing and removing it, the same way as `aiaddon` (`ONIONBOARD_VOICE_TRAINER_ZIP` uses a local zip instead). Not shipped with the app or its installer |
| `soundboard/addons/clipaddon.py` | the optional Voice from a clip add-on: its `clip-voices` GitHub release, downloading and checking its zip, installing and removing it (`ONIONBOARD_CLIP_VOICES_ZIP` uses a local zip instead). Not shipped with the app or its installer |
| `soundboard/addons/watchaddon.py` | the Onion Watch add-on: its latest GitHub release, downloading and checking it, installing it, and whether a newer one is out (`ONIONBOARD_ONION_WATCH_ZIP` uses a local zip instead) |

### Windows integration

| file | what it does |
|---|---|
| `soundboard/win/filedialog.py` | Windows' open, save and folder window (`IFileDialog`) on the thread that asks; used only by `ui/kit/dialogs/filewindow.py` |
| `soundboard/win/filelock.py` | which programs have a file open (Windows' Restart Manager), for the log when `config.json` can't be replaced |
| `soundboard/win/shellicon.py` | the app icon in the theme's colours outside its windows: writes `%APPDATA%\OnionBoard\icons\onionboard-<hash>.ico`, puts it on the main window's relaunch properties (taskbar right-click menu, a pin) and on this copy's own *Onion Board* Desktop / Start menu / taskbar-pin shortcuts |
| `soundboard/win/thumbbar.py` | the buttons in the taskbar's hover preview of the main window (play last, pause, stop all, random, Live / Muted), through `ITaskbarList3`; the window's `nativeEvent` hands it the clicks |
| `soundboard/win/traycalls.py` | tray notifications and icon changes that never wait for a hung Explorer: it's asked on a thread of its own first (`say`, `run`). Use it for every `showMessage` |
| `soundboard/win/screenkeep.py` | keeps Qt's screens while Windows lists no monitor (Qt would drop them all, and the next window made would end the app): holds back the messages that make Qt count the monitors, and answers Qt's own count (its plugin's `EnumDisplayMonitors`) with Windows' "WinDisc" stand-in when there are none; `status()`: its counts for crash reports (on or not, spells held, spells stood in for, monitors listed, seconds since the last display change); `changes_within()`: how often the screens changed lately, for freeze reports |
| `soundboard/win/covered.py` | is another program's window (a full-screen game, a maximised program) in front and over all of ours: the main window's tick then slows to the minimised pace, since Qt still calls it visible |
| `soundboard/win/stillwindow.py` | a still picture of a window over the window itself, as a plain Windows window (`sizeswap.py` changes the size behind it) |
| `soundboard/win/winshot.py` | finds a program's main window and copies a shrunk picture of it (PrintWindow + halftone StretchBlt); says when it's minimised, gone or black |
| `soundboard/win/exeicon.py` | a program's icon read from its .exe on the thread that listed the programs, not on the UI thread (the shell call held the GIL and made sounds skip) |
| `soundboard/win/recyclebin.py` | a file to the Recycle Bin or left alone, never deleted for good (no bin on its drive, the bin off or too small): `to_bin`, used by *Save over the original* and *Shrink sounds* |
| `soundboard/win/winpath.py` | paths through folder links newer Windows 11 refuses to follow (error 448): the same path resolved past the link |
| `soundboard/win/systools.py` | Windows' own tools (netsh, taskkill, powershell, schtasks…) by their full path in System32, never found by name in a folder someone else can write to |

### Theme data

| file | what it does |
|---|---|
| `soundboard/style/` | the style kit, shared with Onion Watch (which carries an exact copy; imports nothing else from the app, `tests/ui/test_style_kit.py`): `palettes.py` (the themes' colours, `finish()` works out the derived tokens), `textures.py` (Textured's tiles), `bunnyfit.py` (Bun's outfit for each theme, drawn in layers by `bunny.py`; [MASCOT.md](MASCOT.md)), `owl.py` (Hoot alive, `OwlWidget`, wearing the same outfits; re-exports `owllooks.py`, his colours and look per theme, and `owldraw.py`, his shapes and `draw_owl`), `mascotlines.py` (what Bun and Hoot say when clicked, in each theme's character), `appstate.py` (`active`, `pause_in_background`, `snap_to_pixels`), `cover.py` (a still of a window, fading in and out over a theme switch: `ui/window/appearance/themecover.py` puts Bun on it), `hooks.py` (the current theme and translation, connected by `theme.py`) |

### Other soundboards

| file | what it does |
|---|---|
| `soundboard/otherboards/` | Import from another soundboard. `__init__.py`: what the readers share (Entry rows, the list of sources, the installer's queued-import note); only when the user asks (Backup menu, setup guide, the installer's boxes, or a dropped board file) |
| `soundboard/otherboards/soundpad.py`, `resanance.py`, `soundux.py`, `expboard.py` | the readers: Soundpad's `soundlist.spl` XML, Resanance's LiteDB 5 `Resanance.db` (read page by page, no LiteDB needed), Soundux's `config.json`, EXP Soundboard's board JSON (found through Java's Preferences in the registry) |

### Voice chat simulation

| file | what it does |
|---|---|
| `engine/sim/codecsim.py` | development bench: runs audio through Discord's and ~20 game voice stacks' Opus pipelines (ffmpeg's libopus, plus Discord's ~94 Hz capture high-pass, measured in a real call) and measures what's lost, including a frame-by-frame spectral distance that hears noise fill and warble |
| `engine/sim/chatsim.py` | development tool: simulates a voice chat's mic cleanup (noise suppression, gain control, gate) so the bench and tests can measure it and check the Discord check against it |
| `engine/sim/realproc.py` | development tool: the same mic cleanup with the real libraries (WebRTC's audio processing via LiveKit, RNNoise), from the bench environment (`tools/requirements/requirements-bench.txt`) |
| `engine/sim/proxsim.py` | development tool: proximity chat on the listener's side (distance fade, walls, walkie-talkies and radios) from each game's published or decompiled defaults |
| `engine/sim/chatcheck.py` | the Discord check: a test sound, and how to tell from Discord's Mic Test playback whether its noise suppression, gate or gain control is changing your sounds |

### Build and repository files

| file | what it does |
|---|---|
| `addons/streamdeck/` | the Stream Deck plugin (plain Node 24, no libraries): `bin/onionboard.js` finds the control API's port and key in `config.json` and draws the keys, `bin/actions.js` the core (events, polling, drawing), `bin/features/` one file per feature (sounds, pages, switches, voice, board control, FX, radio, apps, Stream Deck+ dials), `ui/` a key's settings panel (`ui/panel/` one script per feature); its README says how to try and pack it. Pictures: `tools/pictures/make_streamdeck_icons.py` |
| `engine/native/dsp/` | the audio maths in C++ (`obdsp.cpp`): the filters of `engine/dsp/dsp.py`, reverb, echo, compressor, oversampling, phase-aware mono, Clean mic's gate, bit crusher, chorus, wobble, the pitch shifter's splice search, the lowpass on sped-up sounds, and whole voice effects in one call (Robot's vocoder, Studio polish's de-esser and limiter, the tanh waveshapers of Distortion and warmth, the Singing monk's and the made-up animal calls' buzz). Plain functions over caller-owned memory, through ctypes (`engine/dsp/nativedsp.py`). `engine/dsp/dsp.py`'s filters, `running_min` and `hermite` have no Python version left in the app; `tests/engine/test_nativedsp.py` and `tests/engine/test_dsp.py` check the C++; `fuzzhost.cpp` is its stress test (`tools/buildtools/fuzz_dsp.py`) |
| `engine/native/engine/` | the native playback engine (`obengine.cpp`, with miniaudio 0.11.22 vendored in `miniaudio.h`: public domain or MIT-0; unchanged but for the lines marked "Onion Board:", which close handles a failed open left behind and keep Windows' own error number): three lanes, one per output (what others hear, the headphones, the stream output), plus up to eight for *Also play on* (each plays only what the send lane hands it in C++), each its own playback stream (WASAPI; PulseAudio / ALSA on Linux; the null backend for tests) or pulled (`ob_eng_pull` / `ob_eng_render`: no device, its blocks made on the caller's thread). A lane mixes the sounds (at the live speed: a cubic read, lowpassed first when faster, then the live pitch shifter and the live effects (bass, treble, muffle, distortion, echo, reverb, volume, stop all's fade) on the sounds bus, and a sound's own live stage from Edit sound (its speed, pitch, Live controls stages and boost, as `Staged` in `obengine.cpp` runs them, for up to four sounds at once); a one-shot's volume line (`volumeline.gain` over where it's read, sent with `ob_eng_line` before it starts or while it's dragged); the app's own playback is left at speed 1) and the radio, the mic and captured programs (pushed into lock-free rings that follow the writer's clock; the radio and the programs' sum each through their own live pitch and effects), then the output's whole chain: EQ, the destination mode, ducking, phase-aware mono, volumes, the limiter or safety limiter (`engine/native/dsp/obdsp.cpp`, built in). Python registers each sound's array once (played in place, never copied), sends play / stop / pause / seek / volume / speed through each lane's single-producer queue and the chain's settings as one `Params` block (triple-buffered); `ob_eng_kill`, `ob_eng_active` and `ob_eng_write` are the lock-free calls the Python audio threads make. The callback never calls Python, allocates, locks or waits. Straight into the mic, its **mic pump** (`ob_mp_*`) runs the send lane pulled on its own thread, paced by the clean mic the mic effect publishes in its ring file: each block is mixed and written into the ring with no Python; Python's voice effects come back as an insert, used if it's there before the effect needs the block, else that block's voice is the clean mic (silence while the voice is changed: never the real one), and the sounds go on either way. The mic's way in runs in the pump too: the dead-channel check, *Keep my voice at one volume* (obdsp's leveler) and, while you hear yourself, your voice into the headphones' lane with the howl guard (`ob_howl_*` in `obvoice.cpp`) listening. It plays everything the app plays: there is no Python mixer to fall back on (without the DLL no sound plays, and the app says so). `obvoice.cpp`, built into the same DLL, is the voice changer's effects (`engine/dsp/voicefx/native.py`). `fuzzhost.cpp` is its stress test (`tools/buildtools/fuzz_engine.py`: random and hostile commands and settings to every lane, ring writers on their own threads, lanes closed, pulled and reopened mid-sound, every sound ending at a page nobody may read and locked the moment it's let go of) |
| `engine/native/directmic/` | the mic effect (`obmic.cpp`, runs inside Windows' audio engine) and `testhost.cpp`, which loads it like Windows does for the tests; `fuzzhost.cpp` throws hostile ring files at it (`tools/directmic/fuzz_directmic.py`). `../engine/micpick.h`, shared with the engine: which inputs of a mic with three or more are heard |
| `addons/` | add-ons shipped with the app: `retro-fx` (an effects module, the example to copy), `live-voice` (a service module with its own Python environment) and the `translate-<language>` modules, one per *Speak in* language (a manifest naming a model that's downloaded only when picked), and `voice-import` (PyTorch, set up the first time you import an AI voice model; RVC models also download `rvc-shared.zip` from the `rvc-voices` release, see its README). Remote add-ons such as Onion Pocket are installed into `%APPDATA%\OnionBoard\modules`. `ai-voices` (real-time voice conversion: onnxruntime + a Beatrice 2 model, see its README) lives here too but isn't built into the app: it's downloaded from its own release (`tools/buildtools/make_ai_voices_zip.py` packs it). So is `pocket-tts` (voices from a clip: onnxruntime + Kyutai's Pocket TTS, see its README; `tools/buildtools/make_pocket_tts_zip.py` packs it), and `voice-trainer` (train an AI voice of your own on an NVIDIA card: PyTorch + beatrice-trainer; `tools/buildtools/make_voice_trainer_zip.py` packs it) `clip-voices` (a voice from a ~10 s clip for sounds: Seed-VC in ONNX on DirectML, built from voxshift's export code, GPL-3, see its README) is the same: its zip and its model's 25 MB parts come from the `clip-voices` release (`tools/buildtools/make_clip_voices_zip.py` packs them and writes its `pack.json`) |
| `tools/build.ps1`, `tools/packaging/installer/` | the PyInstaller build and the Inno Setup installer (`tools/packaging/installer/OnionBoard.iss`); `tools/packaging/installer/install-vbcable.ps1` downloads VB-Cable, checks its signature and installs it (used by the app and the installer) |
| `assets/onionboard.ico` | the .exe, installer and shortcut icon, generated by `tools/pictures/make_icon.py` |
| `tools/` | Subfolders hold the development-only tools: `pictures/` (the README and website screenshots, promo art, icons, Bun's installer art and picture sheets), `voicetests/` (measuring what game and Discord voice chat do to the sounds), `directmic/` (building, checking, fuzzing and kill-testing the mic effect) `checks/` (the checks precommit and CI run: translations, types, the module table, sound packs, UTC commit times) and `buildtools/` (the steps `build.ps1` runs, the add-on zips and the downloads a build or a source run needs); everything else sits at the top. `install.bat` / `install.ps1` / `run.bat` (run from source: set up `.venv` and shortcuts, then launch), `directmic/build_directmic.py` (builds the mic effect `obmic.dll` with MinGW-w64's g++; `--testhost` also builds the test host), `buildtools/build_cleanup.py` (freezes `soundboard/core/upkeep/cleanup.py` into the one-file `dist\OnionBoardCleanup.exe` for the `cleanup-tool` release), `buildtools/build_michelper.py` (freezes the mic helper `obmichelper.exe` with the effect DLL into `build\michelper`; a `--console` build with its Python archive beside the .exe, both to avoid antivirus false positives; warns but still builds on PyInstaller's stock bootloader), `buildtools/build_bootloader.ps1` (rebuilds PyInstaller in `.venv` with a bootloader compiled by gcc, as virus scanners flag the stock one; `build.ps1` runs it when needed), `directmic/sim_directmic.py` (fuzzes the mic effect's admin install / uninstall against a fake registry, killing it at every write, and the mic helper killed at every step), `buildtools/fetch_tor.py` (unpacks Tor into the gitignored `vendor\tor` to try Tor mode from source), `pictures/prepare_art.py` (turns generated pictures into `assets/art/<key>.png`, see its README), `pictures/make_icon.py` (regenerates `assets/onionboard.ico` from the logo in `ui/kit/visuals/logo.py`), `pictures/make_bunny.py` (renders the installer artwork from `bunny.py`; `--preview` for a sheet of poses), `pictures/site_mascots.py` (writes the website's Bun and Hoot into `site/index.html` and `site/home.css` from `bunny.py` and `owl.py`, in each theme of the site's look switcher), `pick_tests.py` (the test files a branch's changes need: CI runs only those on a PR, without the slow tests `slow_tests.json` lists; `--local` adds uncommitted files), `precommit.ps1` (ruff, the sensitive scan and the translation check in one command; `-Tests` adds the picked tests), `release.py` (a release's version bump: `__version__`, the changelog heading, the release line), `checks/check_code_doc.py` (this table lists every module: CI's pick job), `check_sensitive.py` (secrets / personal-data scan, also the pre-commit hook; your own patterns go in a root `.sensitive-patterns`, see `sensitive-patterns.example`), `buildtools/make_notices.py` (third-party licences for the build), `buildtools/codesign.py` (the release workflow's code signing: copies Onion Board's own programs out of a build for SignPath and puts the signed ones back), `buildtools/prune_build.py` (drops the unused parts of Qt and scipy from the PyInstaller output; `--dry-run` lists them), `buildtools/rthook_scipy.py` (the built app's stand-in for `scipy.special`, so the 11 MB behind it doesn't ship), `buildtools/installer_dupes.py` (lists the build's files with the same bytes as another for the installer, which then stores each once), `buildtools/vc_runtime.py` (keeps one, the newest, Microsoft C++ runtime in the PyInstaller output, so an older `msvcp140.dll` from the build PC can't stop Qt loading; `--dry-run` lists the copies), `buildtools/version_info.py` (writes the .exe's version resource from `soundboard.__version__`, so Windows and its firewall prompt name it "Onion Board"), `voicetests/codec_bench.py` (what voice chat does to your sounds, in numbers), `voicetests/discord_roundtrip.py` (the same measured through a real Discord call to a second client), `voicetests/dest_fit.py` (which *Who's listening* mode suits each game), `voicetests/game_capture.py` (which mic Windows gives a game, its resampling and ducking), `voicetests/steam_voice_roundtrip.py` (Steam's own voice codec, measured on one PC), `voicetests/game_roundtrip.py` (a real game, recorded by a friend in the lobby, whose PC runs `voicetests/game_listener.py`), `docs.py` (the README and website in one go: the screenshots, the version and VirusTotal line from `site/release.json`, the sitemap dates; `--tour` re-records the tour), `pictures/screenshots.py` (renders `site/screenshots/` offscreen from made-up demo data; set `ONIONBOARD_ONION_WATCH_ZIP` to an Onion Watch module zip to include the Triggers tab) `pictures/promo.py` (renders the Triggers promo clips: a made-up game scene drawn with QPainter, a synthesized trombone, ffmpeg) and `pictures/tour.py` (records the feature tour `site/screenshots/tour.webp` from the real app, driven in a window parked off-screen, with the same made-up data as the screenshots) |
| `docs/`, `site/` | `docs/` is the reference docs (this file, DEVELOPING, DESIGN, FEATURES, ...); `site/` is the website at onionalien.com/onionboard, published by `.github/workflows/pages.yml` on every push to main that changes it (its pages, tab icons, `screenshots/` shared with the README, `release.json`, `sitemap.xml` and the search engines' ownership files) |
| `tests/` | the pytest suite, fully headless (Qt's offscreen platform, silent stand-in audio devices, a throwaway profile; nothing is heard or shown): one `test_<module>.py` per module or feature, in a folder for the part of the app it checks (`tests/engine/`, `tests/ui/`, `tests/core/`, `tests/online/`, `tests/library/`, `tests/voice/`, `tests/tools/`, ...; file names stay unique), `conftest.py` for the guards that keep runs fast and isolated, `test_mainwindow.py`'s `window` fixture for a real main window; `offwindows.py` stands in for Windows off it. `conftest.py`, the helper modules and `golden/` sit at the top of `tests/`, and `conftest.py` puts every folder on `sys.path` so tests import each other by bare name. Running them: [DEVELOPING.md](DEVELOPING.md) section 3 |

`pyproject.toml` holds the package metadata (version comes from `soundboard/__init__.py`),
the ruff and pytest settings, and a `soundboard` GUI entry point for `pip install .`.

## The installer

`tools/build.ps1` turns the app into **`dist\OnionBoardSetup.exe`**, the one file to hand
out (how to build, install silently and uninstall: [DEVELOPING.md](DEVELOPING.md)
sections 4 and 5). `tools\packaging\installer\OnionBoard.iss` is Inno Setup 6, and its header comment
lists every page and box. In short:

- Per user, no admin, into `%LOCALAPPDATA%\Programs\OnionBoard`, with the Start menu
  shortcut (the Desktop one is a box). The add-ons in `addons\` (all but `ai-voices`)
  always come along in `{app}\modules`.
- *Your privacy*: what the app connects to, and an *Offline mode* box (ticked: runs
  `OnionBoard.exe --set-offline` before the first start and unticks the boxes that
  download).
- *Pick what you want*: FFmpeg via winget (only offered when it's missing and winget
  is there), live voice-to-speech (`--install-addon live-voice`), Tor (`--get-tor`),
  *Count me in* (ticked, the last page asks where they heard about the app), the
  Desktop shortcut, and under *Advanced* the virtual cable, unticked
  (`tools\packaging\installer\install-vbcable.ps1`).
- *Bring your sounds over*, only when Soundpad, Resanance, Soundux or EXP Soundboard
  has a board on the PC: the ticked ones are copied in at the app's first start.
- Then it opens the app, whose setup guide puts the sounds straight into the mic.
  Uninstalling runs `--direct-mic remove` first (the mic put back as it was; Windows
  asks only if the effect is on a mic) and offers to remove VB-Cable.
- The artwork is Bun, drawn by `soundboard/ui/bun/draw/bunny.py` and rendered by
  `tools\pictures\make_bunny.py` (`--preview` writes a sheet of every pose).

Settings live in `%APPDATA%\OnionBoard\` either way. Saving `config.json` keeps the
last three good copies next to it (`config.json.1` … `.3`, rotated at most once an
hour); a damaged file is set aside as `config.json.broken-<time>` and the newest
backup is used, so the pad list is never silently reset.

## Audio notes

- Local imports link to their original absolute path by default. Settings > Data &
  quality > Local sounds can enable `Config.copy_local_sounds` for new imports.
  Downloads and extracted ZIP files always keep a library file. Both modes decode
  at import and use the same int16 cache (including memory mapping, prefetch and
  effect caches), so live speed, pitch and bass have the same playback path. After
  cache eviction the source must be available again; external files are never moved
  or deleted when removing their pads. Backups include the linked audio itself,
  converting linked videos to audio rather than exporting the whole video.
- Sounds are held as int16 stereo at 48 kHz (half the size of float32; the
  engine scales them in the same multiply as the gain): short ones in RAM, longer ones
  memory-mapped from the cache (`mapped.py`). Sounds of 30 s and up whose file
  libsndfile can seek play straight from that file (`stream.py`) with no decoded copy
  in the cache; only changes a stream can't make (playing backwards, keep-pitch speed,
  effects, an AI voice) are rendered into the cache, and those renders are kept to 2 GB. Only the first 2 hours of a
  file are ever decoded, a second at a time: a sound over a minute (`STREAM_S`) is
  resampled, levelled and written into its cache (and its converted copy) piece by
  piece, never held whole, so a long import costs about as much memory as a short
  one. Video, m4a, aac and wma imports are stored as FLAC of their
  audio rather than a copy of the source, so the library is small and stays playable
  without ffmpeg. Re-importing a file that's already in the library is refused by
  content fingerprint.
- **Per-sound effects are baked in ahead of time**, never run on the audio thread:
  the sound is rendered once in the background (the pad says *applying effects…*)
  and cached as `cache\<id>.<settings-hash>.npy`, next to the untouched original.
  Changing the effects renders a new version and the old one is pruned. Speed and
  pitch are independent: a soxr resample sets the pitch, then a phase vocoder with
  identity phase locking (phase from the mid signal, shared by both channels)
  stretches it to the length the speed asks for. *Tape mode* with no extra pitch is
  a pure resample. Voice effects run per channel in 2048-frame blocks, with room
  for echo / reverb tails, and a module effect that throws is skipped.
- **Edit sound on a playing sound** is heard at once instead: what can run live
  (`soundfx.live_split`: the speed, pitch, Live controls stages and boost) goes on that
  one sound (`Engine.set_sound_live`), read faster like the live speed and run through
  its own `obengine.cpp's Staged`, over a copy with the rest baked in (only a trim, reverse,
  EQ or voice change makes a new one). The native engine's lanes run that stage, as
  `obengine.cpp's Staged` does. Save bakes it all in as above and swaps it in
  under it. The stages and boost are the bake's own `BusFx` code and match it to the
  sample; the speed and pitch match its length and pitch, not its exact waveform.
- **Live speed / pitch** (the `1x` buttons) works differently, because it has to be
  instant. Sounds are read at a fractional rate with cubic interpolation (like a
  tape). A pitch shifter on the sounds bus (the voice changer's WSOLA pitch effect,
  one per channel: 30 ms pieces spliced where the waveforms line up, then resampled;
  about 50 ms of delay; switching it on or off crossfades) then puts the pitch back
  when *Keep pitch when changing speed* is on, and adds the pitch slider on top.
- **Live effects left on rest on silence.** Once a `BusFx`'s input has been zeros and
  every effect's memory has rung out under `REST_FLOOR` (-120 dBFS; an effect says so
  with `Effect.rung_out`), blocks of zeros pass straight through with nothing filtered
  or allocated, and the memory waits as it is. A block with sound, a moved knob or a
  flush wakes it. The native engine's live effects (`obengine.cpp`) rest the same way. A whole chain at full can take about 15 s to get there.
- Radio recordings are spooled to a 16-bit WAV as they happen instead of growing in
  RAM, and the resampled copies kept for non-48 kHz devices are capped at 512 MB (LRU).
  A press never waits for a copy: until it's made (on a thread) the sound is read
  from the 48 kHz original at the device's rate, like the live speed does.
- **The send stage** (`engine/dsp/sendfx.py`, run by the native engine's send lane in C++)
  is the last thing before what others hear (your mic, the cable, or the device the route picked).
  Everything Discord and games send is one channel, so the sounds are downmixed
  here first, per band: a band that is mostly out of phase between left and right
  is summed with the right channel flipped, and wide stereo gets back the power a
  plain average loses (a plain average took out-of-phase bass down 25 dB). Your
  mic is never touched by it. Then a lookahead peak limiter (3 ms) holds the send
  at -3 dBFS, because Opus puts peaks back up by ~2.5 dB and the listener's decoder
  clips them; it turns the level down around a peak instead of bending the
  waveform. Optionally the sounds duck under your voice while the mic hears you.
  Your voice gets one stage of its own, before the sounds are added (on by default,
  `VoiceLeveler`): a slow automatic volume that brings your talking level to about
  -20 dBFS and holds still between words, so the voice chat's own automatic gain
  (which pumps and cuts the sounds) can stay off without friends riding your volume.
- Every device is opened at its **native** sample rate and resampled with soxr.
  Windows' built-in `auto_convert` resampler was measured garbling VB-Cable audio
  (about 70% junk), so it's never used.
- *Send my mic* off (sounds only) keeps the mic stream open, so the meter, the tests
  and live voice-to-speech still hear it; only its mix into what others hear is skipped.
- Virtual cables are hidden from the app's mic list. Picking the cable as the app's
  own mic makes a feedback loop (a loud screech).
- Hotkeys use Windows' `RegisterHotKey`, not a keyboard hook. The app is never in
  the path of your other keypresses, so it can't lag or stick your keys. A hotkey
  you pick is reserved for the app, so don't use one your game needs.
- The app never presses keys for you (no `SendInput`): with push-to-talk in a game
  or Discord, hold your own key while a sound plays.
- Windows draw the ordinary way (no `QT_WIDGETS_RHI`). Forcing GPU drawing gives every
  window its own Direct3D device (16 driver threads and ~30 MB each, never freed).
- `OPENBLAS_NUM_THREADS` is set to 2 when the `soundboard` package is first imported,
  before numpy loads (a value you set yourself wins). numpy's and scipy's OpenBLAS
  otherwise start a pool of one thread per CPU each and reserve ~32 MB per thread: about
  1 GB of commit and 30 idle threads. Add-on helper processes (`net.child_env`) get the
  variable removed again, so their own maths isn't capped by the app's choice.
- Drop-outs reported by the audio driver are counted and shown in a toast (key "audio").
  **⚙ Settings → Audio → Audio buffering: Safer** trades a little delay for bigger
  buffers if a device keeps crackling.
- A stream whose callback stops (headset unplugged, sample rate changed, PC woke from
  sleep) is reopened automatically after 1.5 s of silence from it; a device that failed to open
  is retried every few seconds. That reopening, and the re-scan when Windows lists a
  device PortAudio can't open, runs on the engine's one device thread
  (`engine.DeviceWorker`), never the UI thread: a driver can take seconds to close or
  open a stream when a headset is unplugged, Bluetooth drops or the PC wakes. One
  recovery at a time (`devices.claim()`); `engine.DEVICES` is held while streams open
  or close, and the device lists answer from their last copy during a re-scan.
- The audio callbacks never take the engine lock: the voice list is an immutable tuple
  swapped by the UI thread. The native engine's own callbacks never call Python, allocate,
  lock or wait at all. An exception inside a callback is logged once and that
  block is silent; the stream keeps running.

### Voice background recordings

The voice changer bundles seven CC0 loops in `assets/backgrounds/`, including the
extra rain-on-a-window choice, as Ogg Vorbis (quality 5; each decodes to exactly the
samples of the FLAC it was made from, so the baked-in loop seam stays put). `credits.json` carries source pages, creators,
licenses and file hashes; the packaged third-party notices include these credits.
`engine/dsp/voicefx/backdrop.py` decodes and caches active loops on its worker,
including neutral settings. The audio callback only reads the finished loops, and preview
loading also runs on a worker. A missing loop stays silent without falling back
to synthesis. Source runs read `assets/backgrounds`; packaged builds read the
bundled `backgrounds` directory. Playback requires no network access.
