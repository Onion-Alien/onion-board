# Onion Board for Stream Deck

A plugin for Elgato's Stream Deck and Stream Deck+ that gives you full hardware control over Onion Board.

## Actions

| Action | Controller | What it does |
|---|---|---|
| **Play sound** | Keypad | Plays, toggles, holds (`keyDown`/`keyUp`), solos, or queues one of your sounds. Shows its pad card in your Onion Board theme and lights up with live playback progress. |
| **Stop all sounds** | Keypad | Stops every playing sound (and optionally clears the queue). Lights up crimson with an active count badge while sounds play. |
| **Random sound** | Keypad | Plays a random sound from any category, the category showing, or a specific category. |
| **Switch** | Keypad | Toggles **Live / Muted**, **Voice changer**, **My mic**, **Hear what they hear**, **Mic gate**, **Hotkeys**, **Pause / Resume**, **Radio**, **Radio live**, **Hear radio**, **Stream alerts**, or **Chat commands**, with live synced state. In a Multi Action, *On* or *Off* does just that instead of toggling. |
| **Voice changer** | Keypad | Picks a specific voice or a random voice, with optional timed duration and toggle-off. |
| **Say (TTS)** | Keypad | Speaks a preset line, reads your clipboard, repeats the last line, or stops speaking. |
| **Board control** | Keypad | Play last sound, save instant replay, switch category (specific / next / previous), switch sound mode, queue a category, or clear the queue. |
| **Live FX & combos** | Keypad | Applies a live FX preset, puts one of your saved *My voice combos* on Sounds / Radio / Apps, or resets speed, pitch, and FX. |
| **Volume, speed & pitch** | Keypad | Turns the volume of the sounds, the radio or one program, the speed, or the pitch up, down, or to a set level. The key shows the level; one that sets a level is lit while it's there. |
| **Radio** | Keypad | Plays a favorite station, picks a random station, or stars the playing station. |
| **App audio** | Keypad | Toggles sending a program's sound (e.g. Spotify, Chrome) to others and shows its live status/volume. |
| **Dynamic sound slot** | Keypad | Auto-populates with a pad from the active (or pinned) category and page, mirroring your Onion Board automatically. |
| **Dynamic page** | Keypad | Steps through pages of Dynamic sound slots and displays the current page (`1 / 4`). |
| **Volume dial** | Stream Deck+ | Rotate to adjust Sounds, Radio, or App volume; press to mute/unmute; tap touch strip to reset to 100%. |
| **Speed / Pitch / FX dial** | Stream Deck+ | Rotate to adjust live Speed, Pitch, Bass, Treble, Muffle, Reverb, Echo, or Crunch; press or tap to reset. |
| **Browse dial** | Stream Deck+ | Rotate to browse Voices, Categories, or Favorite radio stations; press or tap to activate. |

Onion Board draws every key itself (`/api/key_image`) with its own pad card, in your theme
and language, so the keys look like the board. When it can't be reached, or it's an older
version, the keys fall back to the plugin's own SVG artwork.

It talks to Onion Board's control API (Settings → Remote → *Remote control*, off by
default). There's nothing to copy: the plugin reads the port and key from Onion Board's
`%APPDATA%\OnionBoard\config.json` (it never writes to it) and only connects to
`127.0.0.1`. If that doesn't work (a portable copy, say), a key's settings have *Connect by
hand* for the port and key from Settings → Remote.

## Ulanzi decks

The packed file also installs in [Taurilanzi](https://taurilanzi.com/en), a free app for the
Ulanzi D200 and D200X that isn't ours: *Install plugin → Install by hand → Install from a file*.
Tried with 2026.1227.231 (its Linux build, on the pretend D200X it has for testing): the keys, their
settings and the dials work. Ulanzi's own app, Ulanzi Studio, has plugins of another kind and
can't open the file.

## Languages

- The keys and dials follow **Onion Board's** language (`language` in `/api/status`), in every
  language it has. An older Onion Board doesn't say: English.
- The action list and the settings panel follow the **Stream Deck app's** language: English,
  German, Spanish, French, Japanese, Korean, and Simplified and Traditional Chinese.

## The files

Plain JavaScript for the Node 24 that Stream Deck 7.1+ runs plugins with: no libraries and
no build step.

- `com.onionalien.onionboard.sdPlugin/manifest.json`: the plugin, its keypad actions, and Stream Deck+ encoders.
- `bin/plugin.js`: Stream Deck starts this; it connects and hands every event to…
- `bin/actions.js`: the core: Stream Deck's events, adaptive polling (250 ms while playing or interacting, 1 s idle, 3 s disconnected), drawing only what changed, and the picture cache.
- `bin/features/`: one file per feature, with what its keys do when pressed and how they look: `sounds.js` (Play, Stop all, Random), `pages.js` (Dynamic slot and page), `switches.js`, `voice.js` (Voice changer, Say), `control.js` (Board control), `fx.js`, `levelkeys.js` (Volume, speed & pitch), `radio.js`, `apps.js`, `dials.js` (the Stream Deck+ dials).
- `bin/levels.js`: the volumes, speed, pitch and effects a dial or key turns: fast turns and presses add up, and one request at a time sends the newest level.
- `bin/words.js` and `bin/lang/`: the words on keys and dials, one file per Onion Board language.
- `bin/common.js`: the action ids and small shared helpers.
- `bin/onionboard.js`: finding the API, requests, switch/knob definitions, and fallback SVG drawing.
- `layouts/`: custom Stream Deck+ touch strip layouts (`bar.json`, `browse.json`).
- `ui/`: a key's settings panel (sound search, category filter, colour swatches, preview). `ui/panel/` has one script per feature, named like `bin/features/`, plus `common.js` and `main.js` (the connection). `ui/lang/`: its texts, one file per Stream Deck language.
- `de.json`, `es.json`, … next to the manifest: the plugin's and actions' names and tooltips, in [Elgato's format](https://docs.elgato.com/streamdeck/sdk/guides/localization).
- `imgs/`: made by `tools/pictures/make_streamdeck_icons.py`; don't edit them by hand.

## Trying it

```bash
node --test addons/streamdeck/test/plugin.test.mjs
```

runs the tests (a stand-in for Onion Board's API; CI runs them too). To try it in the real
Stream Deck app, with [Elgato's CLI](https://github.com/elgatosf/cli):

```bash
npx @elgato/cli@1.10.5 link addons/streamdeck/com.onionalien.onionboard.sdPlugin
npx @elgato/cli@1.10.5 restart com.onionalien.onionboard
```

## Packing

```bash
npx @elgato/cli@1.10.5 validate addons/streamdeck/com.onionalien.onionboard.sdPlugin
npx @elgato/cli@1.10.5 pack addons/streamdeck/com.onionalien.onionboard.sdPlugin -o dist
```

makes `dist/com.onionalien.onionboard.streamDeckPlugin`: double-clicking it installs the
plugin. `tools/build.ps1` does this after the installer (`tools/buildtools/pack_streamdeck.py`)
and every release carries the file.
