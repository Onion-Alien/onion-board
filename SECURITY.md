# Security policy

## Reporting a vulnerability

**Please don't open a public issue for security problems.**

Use GitHub's private reporting instead: go to the repository's **Security** tab →
**Report a vulnerability**. Include what you found, how to reproduce it, and which
version (it's in the title bar).

You'll get an acknowledgement within a week. Fixes ship in a normal release and
the CHANGELOG credits you unless you'd rather not be named.

## Supported versions

Only the latest release gets security fixes.

## What counts

In scope, for example:

- The Radio tab showing a station's name / country as rich text (it's
  community-edited data).
- Another local process or web page connecting to the app's loopback sockets
  (module link) without the per-launch secret.
- Anything reaching the local control API (Settings → Remote → *Remote
  control*, off by default) without its key, from another machine (or, with *Let my
  other devices connect too* on, from outside your own Tailscale network), or through a
  web page (e.g. DNS rebinding), or making it do more than the actions `/api/help`
  lists (`ENDPOINTS` in `soundboard/control/api/remote.py`).
- The phone remote's server (Onion Pocket, off by default) answering without its key,
  from outside the local network (or, with *On mobile data* on, your own Tailscale
  network), or doing more than the actions it lists.
- The installer or `tools/packaging/installer/install-vbcable.ps1` running something that isn't what it
  claims to be (e.g. the VB-Cable signature check being bypassable).
- Crafted audio / video files that cause code execution, not just a failed import.
- *Straight into my mic* (how sounds reach others by default; see [below](#what-straight-into-my-mic-changes-on-your-pc)):
  its effect DLL runs inside Windows' audio engine
  (`audiodg.exe`, as LOCAL SERVICE). Anything another local user or program can write
  into `%ProgramData%\OnionBoard\MicPlugin\ring2.bin` (signed-in users may write it,
  by design) that crashes the audio engine, runs code in it, or reads or writes outside
  the file is in scope; the effect takes the sizes once and checks every sample. So is
  the admin step (`--direct-mic install / uninstall`) installing any DLL but the app's
  own copy, touching any device but a mic Windows lists, or leaving a mic's effect
  settings changed after an uninstall. So is the mic helper (`obmichelper.exe`, run as
  SYSTEM) doing anything for anyone but the account that set it up, running any
  request outside its fixed list, installing any DLL but its own, or writing through
  a link someone planted. Others on
  the PC hearing or changing what goes into your mic through that file is a known part
  of the design (anyone signed in can already record and play audio).
- Anything that sends the user's data off the machine without them asking.
- With a proxy set (Settings → Connection), any request the
  app makes that goes around it, or a DNS lookup of a site's name on this PC
  (see *Through a proxy* below for what it covers).
- The proxy relay on `127.0.0.1` accepting a request without its per-launch secret.

Out of scope:

- **Modules** (`%APPDATA%\OnionBoard\modules\`) are Python code that runs with
  your user's full permissions, exactly like any program you download. A
  malicious module being malicious isn't a vulnerability in Onion Board; a
  module escaping into something the user never installed is. The same goes for
  custom voice programs (a `"command"` in `%APPDATA%\OnionBoard\voices\`, or the
  `piper.exe` there): they're programs you chose to run.
- Games' anti-cheat reacting to global hotkeys or `SendInput` (auto push-to-talk);
  see [Anti-cheat](#anti-cheat) for what the app does and doesn't touch.
- Bugs in Qt that are already fixed upstream. Tell us if the pinned PySide6 is
  behind on security releases, though — that's in scope.

## What the app does on the network

The short version, for users: [docs/PRIVACY.md](docs/PRIVACY.md). So you know what
normal looks like when auditing it:

| When | Where | Why | Switch |
|---|---|---|---|
| You paste a link into *Search sounds* on the Sounds tab | that link's site, via `yt-dlp` (only `http`/`https` links); for a YouTube video link also `i.ytimg.com` and `www.youtube.com/oembed` | looks the link up (title, channel, length, counts) to show it as a card; a YouTube video's card shows straight away with its thumbnail (from `i.ytimg.com`, built from the video's id) and its title and channel (YouTube's oEmbed reply, which gets the link and nothing else), and the look-up fills in the rest. Nothing is downloaded until you press *Play* or *Add* on the card; they then download its audio stream (and, for *Add*, the thumbnail for the pad's picture) into a temp folder, which is deleted once it's imported, or when the link is cleared or the app closes (at the next start, if it couldn't go by then). Outside Tor mode the download starts from that look-up's reply (kept in memory for 10 minutes) instead of asking the site again; over Tor it asks again. The link, channel, upload date, length and view count from that same reply are kept with the sound (and in the tags of its own sound file, so they go along when you send that file to someone; left out of what you upload to the sound store); nothing extra is fetched for them. If Add has no download or card picture for a YouTube video, it requests the thumbnail from `i.ytimg.com` | `sounds_web` |
| You rest the mouse on a YouTube video's card (a search result, or a YouTube link on the Community tab) | `youtube.com` and `googlevideo.com` via `yt-dlp` | looks that one video up ahead, so *Play* / *Add* start sooner: the same requests *Play* would make, without downloading any sound. The reply is kept in memory for 10 minutes. One at a time, 6 in 10 minutes at most; never over Tor, with YouTube switched off, or with *Show pictures* off in Data & quality | `sounds_web` |
| You press Enter in *Search sounds* (or its *Search* button) | `youtube.com` via `yt-dlp` (`music.youtube.com` with *YouTube Music* picked), and `i.ytimg.com` — or, with *SoundCloud* picked above the results, `soundcloud.com` / `api-v2.soundcloud.com` via `yt-dlp`, and `i1.sndcdn.com` — or, with *Myinstants* picked, `www.myinstants.com` directly (its search page, then the picked `.mp3` itself; yt-dlp can't fetch it) | one page of search results for what you typed (titles, channels, lengths, view counts) and their thumbnails; nothing more is fetched per result until you rest the mouse on it (above: no video page, no like or comment look-ups); no audio is downloaded until you press *Play* or *Add* on a result, which then works like a pasted link | `sounds_web` |
| You press *From a link* under *Picture* in a sound's *Edit…* window, or under *Change picture* on an autoplay, and paste a link | the link's site; for a YouTube video link, `i.ytimg.com` instead (its thumbnail, straight away); for a web page, then the server of the preview picture it names (its `og:image` / `twitter:image`, only an `http`/`https` one, never one on this PC or a file share) | gets that one picture (up to 15 MB) for the pad or the autoplay, or the page around it and then its preview picture. Nothing else is fetched, and nothing is sent but the request itself | `sounds_web`: each request under the switch of the site it goes to (YouTube for `youtube.com` / `i.ytimg.com`, SoundCloud, Myinstants, else *Other pasted links*) |
| You open *Free sound packs* (Sounds tab → Library) | `raw.githubusercontent.com` | reads this project's list of free sound packs (`packs/catalog.json`: each pack's name, description, download link and SHA-256). Nothing else is sent | `sound_packs` |
| You open *Free sound packs*, the first time for each pack | `github.com` → GitHub's release download server (`release-assets.githubusercontent.com`) | downloads that pack's small preview zip (a few of its sounds, cut short, with their pictures; only from this project's own `github.com/…/releases/download/` link, HTTPS only) into `%APPDATA%\OnionBoard\packs\previews\` and checks it against the SHA-256 in the list; after that it's read from there. Pressing one plays it to your headphones only. Nothing else is sent | `sound_packs` |
| You press *Add to my board* on a pack there | `github.com` → GitHub's release download server (`release-assets.githubusercontent.com`) | downloads that pack's zip (only from this project's own `github.com/…/releases/download/` link, HTTPS only) into `%APPDATA%\OnionBoard\packs\` and checks it against the SHA-256 in the list; a file that doesn't match is deleted. Its sounds are then imported like a dropped backup zip. A links pack has no zip here: its preview and *Add* fetch each listed `.mp3` straight from `www.myinstants.com`, the way a pasted Myinstants link is (that link's switch, proxy and Tor settings) | `sound_packs` |
| Onion Board starts (with the *Community* tab on and the sound store not switched off) | `onion-board-store.onion-alien.workers.dev` (this project's own server, on Cloudflare) | reads the first page of every list the tab opens on at once (each order of every sound, of the store's own and of each category: names, tags, vote counts, about 70 KB compressed), the same for everyone and sent with no id, and keeps it in `%APPDATA%\OnionBoard\store\catalog.json` so the tab and its categories open at once. Your own votes are kept beside it (`votes.json`, two days) so your thumbs show on those lists | `sound_store` |
| You open the *Store* tab before that list has come, search it, pick an order that isn't in it, press *Refresh* or *Show more* | `onion-board-store.onion-alien.workers.dev` (this project's own server, on Cloudflare) | reads a page of the sound store's list (names, tags, vote counts). It sends a random id this install made for itself (`store_id` in the config: not tied to you, the PC or the app's other ids) so the list can show your own votes; the server keeps only a salted hash of it, and a salted hash of your address only to stop one address flooding the store | `sound_store` |
| You pick *Myinstants* in Community, one of its countries, or search it there | `www.myinstants.com` | reads that country's list, or sends the words you typed once you press Enter. Playing or adding one is the same as a pasted Myinstants link | `sounds_web.myinstants` |
| You search *Freesound* in Community (its first list is in the app and asks nobody) | `api.openverse.org` | sends the words you typed once you press Enter, to find CC0 sounds on Freesound | `sounds_web` |
| You pick *SoundBible* in Community, or search it there | `soundbible.com` | reads its list of free sounds, or sends the words you typed once you press Enter | `sounds_web` |
| You play or add a Freesound or SoundBible sound there | `cdn.freesound.org` or `soundbible.com` | downloads that MP3 (up to 4 MB) into `%APPDATA%\OnionBoard\store\` | `sounds_web` |
| You open Community sounds or refresh the list | the same server | reads recent approved member sounds without an install ID. *My submissions* uses the store ID to retrieve review statuses for files and links from this installation | `sound_store` |
| You press ▶ or *Add* on a sound there | the same server | downloads that sound (up to 4 MB) into `%APPDATA%\OnionBoard\store\`; *Add* then imports it like a dropped file. A shared *link* has no file on the server: ▶ / *Add* hand it to the link downloader, exactly as if you had pasted it on the Sounds tab (that site, its own switch) | `sound_store` |
| You press 👍 / 👎 or report a sound there | the same server | sends your vote (or the reason picked) with the random id above, so one install gets one vote per sound. The server logs each vote, report and share with its time and the two salted hashes (never the id or address itself), to spot abuse, and deletes those lines after 90 days. A separate security log keeps every refused call and every vote, report and share for 30 days: when, what was asked and answered, the same two salted hashes, the browser or app name it sent, the country and network name Cloudflare gives for the address, and for a refused upload its file name and first 16 bytes | `sound_store` |
| You press *Share* in the *Share a sound* window (or *Share to the store* on a downloaded sound's right-click menu) | the same server | uploads the file you picked, the name and tags you typed and that you ticked the agreement (it's yours, CC0); or, for *A link*, only the link (to a video or sound site), name and tags. Both include a preset cover number and optional category. It waits to be checked before anyone else sees it | `sound_store` |
| You open *Overlays* in Community, vote on or report a layout there, or press *Share* in the *Share a layout* window | the same server | reads the list of overlay layouts people shared (your random id goes along, to show your own votes), and sends a vote or a report as for a sound. *Share* sends the name and description you typed and the layout: which of the overlay's parts are hidden, where each piece is, its size and its background's strength. Never your sounds, hotkeys, monitor or where on the screen it opens. A layout's share code is made and read on your PC and sends nothing | `sound_store` |
| A YouTube look-up or download whose player challenge yt-dlp has to solve | nothing: a JavaScript engine on this PC (Deno, Node or Bun when one is installed at a version yt-dlp supports, else the app's own QuickJS, `qjs.exe`) | yt-dlp hands it the YouTube player script it already downloaded and reads back the answer. The engine is started as a local program with a script file only; it makes no connections of its own | `sounds_web` (it only runs as part of a YouTube request) |
| You click *Connect Twitch* (Settings → Remote; nothing until you do), and from then on while the app runs and you're connected | `id.twitch.tv`, `api.twitch.tv`, `eventsub.wss.twitch.tv` | signing in uses Twitch's device code: you say yes on twitch.tv, so your password never goes through the app; Twitch hands back a token for what the card needs (channel point rewards and redemptions, bits, subs, follows, hype trains, reading chat and posting a chat command's reply), stored in `config.json`, never exported with a backup or logged. While connected the app keeps one socket open to Twitch's event service (EventSub) for your channel's redemptions, cheers, follows, subs, raids, hype trains and chat lines, and asks Twitch's API who you are, your rewards' names, to send those events, to post a reply in your chat, and once an hour whether the sign-in still works. Your channel's name is never sent anywhere else unless you tick the card's *Let the Onion Board developer see this channel's name* (see [the usage count](#the-anonymous-usage-count-count-me-in)). *Disconnect* asks Twitch to revoke the token and forgets it. Its own switch in Settings > Privacy & security; Offline mode, the proxy and Tor apply | `twitch` |
| When you click *Update now* / *Reinstall* (Settings → Updates → *Helper programs*) or *Update downloader* (on a link that failed to download), or — unless you untick *Update automatically*, on by default — once a day (again after 1 and 10 minutes when the connection dropped) and after an *Add as sound* that failed | `raw.githubusercontent.com`, `files.pythonhosted.org` | reads this project's list of approved `yt-dlp` versions (`pins/yt-dlp.json`: each version with the address and SHA-256 of its `yt-dlp` and `yt-dlp-ejs` wheels). A version gets on it through a reviewed pull request, opened by a weekly job once the wheels' PyPI attestations show they were built and uploaded by yt-dlp's own GitHub release workflows. The app takes the newest listed version that runs on its Python, has been on PyPI for at least 3 days and is newer than what it has (never older than the built-in copy); if there is one, it downloads those two wheels from PyPI's file server, checks each against the list's SHA-256 (not PyPI's), and unpacks them into `%APPDATA%\OnionBoard\yt-dlp\`. That code then runs inside the app, like the bundled copy it replaces. `pypi.org` itself isn't asked | `ytdlp_update` |
| You click *Force update* (Settings → Updates, yt-dlp) and then *Install anyway* in its warning | `pypi.org`, `files.pythonhosted.org` | for when downloads broke and no approved version fixes them yet: asks PyPI for its newest final `yt-dlp` release that runs on the app's Python (not on the approved list, not 3 days old), downloads its wheel and the `yt-dlp-ejs` wheel it pins, checks each against PyPI's own SHA-256 only, and unpacks them into `%APPDATA%\OnionBoard\yt-dlp\`. Never older than the copy in use. *Reinstall* goes back to an approved version | `ytdlp_update` |
| Unless you untick *Check for updates* (Settings → Updates): as the app starts (installed app with *Install updates by themselves* ticked) or 45 s after start, then about every hour; or when you click *Check now* | `api.github.com` | asks for this project's latest release (version number, release page, the first lines of its notes, and its installer's download link and SHA-256). If it isn't an urgent fix, it also asks for the last 10 releases, to see whether one you skipped was urgent. The automatic check offers a release once it's been out 30 minutes (an urgent fix right away). With *Install updates by themselves* (Settings → Updates; **on by default** in the installed app) a newer version is downloaded and installed as the app starts, or while it runs when no sound is playing, the same checked way as *Update now* below; untick it and a newer version is only announced, and nothing is downloaded until you click *Update now* | `app_update` |
| You click *Update now* on a newer version, or *Install updates by themselves* (on by default) installs it (installed app only; a copy running from source only opens the release page) | `github.com` → GitHub's release download server (`release-assets.githubusercontent.com`) | downloads that release's `OnionBoardSetup.exe` (only from this project's own `github.com/…/releases/download/` link, HTTPS only) into `%APPDATA%\OnionBoard\updates\` and checks it against the SHA-256 GitHub lists for it; a file that doesn't match is deleted. When you click *Restart now* the app closes and runs it silently over the installed copy (never the virtual cable, FFmpeg or live-voice extras), then the installer opens the app again. Downloaded installers are removed on the next start | `app_update` |
| Putting the mic effect on your mic fails, or the effect won't run on it (*Not running* on the mic card), or Windows took it off, and *Count me in* is ticked (installed app only, not in Offline mode; at most 3 a launch and one for all copies running at once, and the server keeps at most 5 a day from one address) | `onion-board-store.onion-alien.workers.dev` (Onion Board's own server, on Cloudflare) | the set-up's log, sent by itself with nothing to click: [The mic set-up log](#the-mic-set-up-log) below | `usage_stats` |
| Unless you untick *Count me in* (the installer, or Settings → Privacy & security): once a day, once on *Update now*, and on closing the app if anything waits for the next count (installed app only) | `onion-board-count.onion-alien.workers.dev` (this project's own server, on Cloudflare) | the anonymous usage count: the version, a short tag made from a random ID on this PC, which tabs and features were used and problem counts, as fixed names and buckets. Exactly what, when and what never: [The anonymous usage count](#the-anonymous-usage-count-count-me-in) below | `usage_stats` |
| You open the Radio tab (or start the app with Radio as the last tab you used: the app reopens it), or a phone remote / the control API asks for the popular stations or searches them | `*.api.radio-browser.info` | the station directory: the ~3000 most-listened stations with a location (cached for a day), your searches, and — only if you tick *Share play counts* (Settings → Privacy & security, off by default) — a "click" when you start a station (Radio Browser's own popularity count). Nothing else about you is sent. The map's country outlines ship with the app and load from its own folder: no CDN is contacted | `radio` |
| You play a radio station | that station's stream server (the address listed for it in the directory; its `https` address when the directory lists one, so the network in between can't see which station). If that address is a playlist file, the server of the first stream it lists | the stream itself, decoded by Qt Multimedia (FFmpeg) and played through the app's audio engine. If it won't play, the app asks that server once more for it (one request, the start of the stream only), and only if the server refuses it, for up to 40 other stations the directory lists on the same server, so the ones it refuses too are left off the map for a day | `radio` |
| You speak a line with a custom voice server you added (Voice tab → More options → *Custom voices*; a `.json` with a `"url"` in `%APPDATA%\OnionBoard\voices\`) | the address you gave it (normally a TTS server on your own PC, e.g. `127.0.0.1`) | sends the line's text (and the voice / model / API key you entered) and gets the spoken audio back. Nothing is sent until you add one | `voice_servers` |
| You press *Make the voice* in Voice → AI | the AI service you picked there: `api.openai.com`, `api.anthropic.com`, `generativelanguage.googleapis.com` or `openrouter.ai` | your API key (only to that service, never on a redirect), the words you typed and the list of the voice changer's effects; it answers with effects and settings, which are read like any shared voice (unknown ones dropped, every number kept inside its slider). Nothing about your mic or your sounds is sent. Once it works, the key is kept in Windows Credential Manager | `voice_servers` |
| You install the app and FFmpeg isn't on this PC yet (always, no box, but the installer's options page says so first; not in Offline mode or on the app's own updates) | `winget` (Microsoft's package source, then the FFmpeg build it points to) | installs `Gyan.FFmpeg.Essentials` | — (the installer) |
| FFmpeg is missing or won't start when the app starts (checked behind the loading screen by running `ffmpeg -version` on this PC; the download starts once the window is up, or when you switch off what kept it from going online, or when a link you add or play needs it, and shows on a bar with *Stop*), and not in Offline mode, Low data mode, with this switch off or after *Don't ask again*; or you press *Fix it*, *Get FFmpeg* or *Reinstall* (the bar, or Settings → Data & quality; pressing it while this switch is off switches it back on) | first `winget` (Microsoft's package source, then the FFmpeg build it points to; it goes direct, not through the app's proxy or Tor, so it's skipped when Connection is set to either); if that's missing, doesn't work or stands still for 2 minutes (it's ended and what it left is cleared), `github.com` → GitHub's release download server (`release-assets.githubusercontent.com`), then `www.gyan.dev` (the FFmpeg builder's own site) | winget installs `Gyan.FFmpeg.Essentials` (about 100 MB): a plain install, then `--force`, then `winget uninstall` and a fresh install while it still won't start. Otherwise the app downloads a pinned essentials build's zip (`ffmpeg-9.1-essentials_build.zip`, about 115 MB) through the app's connection setting, up to 3 tries on each site, checks it against the SHA-256 pinned in `soundboard/online/tools/ffmpegget.py` (a file that doesn't match is deleted, never unpacked) and keeps only `ffmpeg.exe`, `ffprobe.exe` and the licence, in `%APPDATA%\OnionBoard\ffmpeg\bin` | `ffmpeg_download` |
| You install the virtual cable (only if you choose to: sounds go straight into your mic by default, so its box in the installer is unticked; also the setup guide's and Setup tab's *Install the free virtual cable* button) | `vb-audio.com` | downloads VB-Cable; the installer's signature is checked before it runs | `setup_downloads` (not the installer's box) |
| You press *Get Tor* / *Update Tor* (Settings → Connection), or tick *Private connection (Tor)* in the installer (unticked by default) | `dist.torproject.org`, or `archive.torproject.org` once dist no longer has this version (through your proxy if *Connection* is set to one; when updating, through the Tor that's already there if Tor is picked) | downloads the Tor Project's Tor Expert Bundle for Windows (about 22 MB), checks it against the SHA-256 pinned in `soundboard/online/tools/torget.py` (taken from the release's GPG-signed checksum list; a download that doesn't match is thrown away) and unpacks only `tor.exe`, `lyrebird.exe`, `pt_config.json` and their licence texts into `%APPDATA%\OnionBoard\tor\bin\`. The app doesn't ship Tor. Where Tor is blocked, this download often is too | `tor_download` |
| Install from source (`tools/install.ps1`) | PyPI, and `winget` if you accept installing Python | the app's `tools/requirements/requirements.txt` | — |
| You install a module (its Install button, its `install.bat`, or the installer's *live voice* box) | PyPI, via `pip`, plus whatever the module fetches | that module's `requirements.txt`; *live-voice* downloads a Whisper speech model from Hugging Face (via `faster-whisper`), and picking a different model in the Voice tab downloads that one the first time it starts. Each time live voice starts, `faster-whisper` also asks `huggingface.co` whether the model has changed (no audio or text is sent) | `addons` (pip); `voices` (the speech model) |
| You install or repair live voice or AI voices (Voice tab, or the installer's *live voice* box) and this PC has no Python 3.12, 3.13 or 3.14 of its own (or the one it was set up with is gone) | `api.nuget.org` (python.org's own `python` package) | downloads Python 3.14.10 (about 15 MB) through the app's connection setting, checks it against the SHA-256 pinned in `soundboard/online/tools/pyget.py` (a file that doesn't match is deleted, never unpacked) and unpacks it into that add-on's own `.python` folder. Nothing is installed on the PC; it goes when the add-on does | `addons` |
| You click *Add Onion Watch to this tab* on the Triggers tab | `api.github.com` | asks for the Onion Watch project's latest release (version number, release page, the first lines of its notes, and its add-on zip's download link and SHA-256) | `addons` |
| Right after that, or when you click *Update* on the Triggers tab | `github.com` → GitHub's release download server (`release-assets.githubusercontent.com`) | downloads `OnionWatch-module.zip` (only from `github.com/Onion-Alien/onion-watch/releases/download/`, HTTPS only) into `%APPDATA%\OnionBoard\updates\`, checks it against the SHA-256 GitHub lists for it, and unpacks it into `%APPDATA%\OnionBoard\modules\onion-watch\` only if every file stays inside that folder. That code then runs inside the app, like any module. The zip is deleted afterwards | `addons` |
| Once Onion Watch is installed, with the update check above (only while *Check for updates* is ticked) | `api.github.com` | asks for Onion Watch's latest release too. A newer one is only offered on the Triggers tab; nothing is downloaded until you click *Update* (or, with *Install updates by themselves*, the row below) | `addons` |
| The update check as the app starts, with *Install updates by themselves* ticked (Settings > Updates; an installed copy, not one run from source) | `api.github.com`, then `github.com` → GitHub's release download server | for each add-on you installed from GitHub (Onion Watch, Onion Pocket, AI voices), asks for its latest release as the rows here do, and when it's newer than yours downloads and installs it the same way as its *Update* button: the same download links, SHA-256 check and folder. Onion Watch and Onion Pocket run the new version from the next start; AI voices waits while one of its voices is on. A downloaded language that has no voice of its own yet gets it, as its *Download the voice* would (that row's `voices` switch). Copies that came with the app are left to the app's update | `addons` |
| You pick a language under *Speak in* (Voice tab) and press its *Download* button | `argos-net.com` | downloads that language's translation model (65–196 MB) once, checks it against the SHA-256 in its add-on's `module.json`, and unpacks only the model files into `%APPDATA%\OnionBoard\translation\`. Translating what you say then happens on your PC | `voices` |
| You pick an animal voice (*Cat*, *Dog*, *Goat*, *Duck*, *Pig*, *Sheep*, *Cow* or *Farm*, or switch on its effect) with the voice changer on, the first time (and again after a try that failed) | `onionalien.com` (this project's website, which keeps exact copies of the recordings from Wikimedia Commons, BigSoundBank and Freesound); when it can't give a file, `raw.githubusercontent.com` (the same files in this repo's `packs/voice-sounds`) | downloads the public-domain (CC0) recordings that voice plays: one to six files each (about 1.3 MB for Cat and Dog together, 3.3 MB for the five farm animals, which Farm uses too, plus 0.9 MB for its cowbell and donkey), from the addresses pinned in `engine/dsp/voicefx/critters.py`, into `%APPDATA%\OnionBoard\cache\voice-calls\`, each checked against the SHA-256 pinned there (a file that doesn't match is deleted and never used). After that they're read from there. Until they're in, or offline, the voice uses a made-up call. Nothing is sent but the requests themselves | `voices` |
| You pick the *Fart* or *Drum kit* voice (or switch on its effect) with the voice changer on, the first time (and again after a try that failed) | `onionalien.com` (this project's website, which keeps exact copies of the recordings from BigSoundBank and Freesound's previews of public-domain uploads); when it can't give a file, `raw.githubusercontent.com` (the same files in this repo's `packs/voice-sounds`) | downloads the public-domain (CC0) recordings the voice plays: 13 files of farts (about 1 MB) or 9 of drums (about 0.5 MB), from the addresses pinned in `engine/dsp/voicefx/critters.py`, into `%APPDATA%\OnionBoard\cache\voice-calls\`, each checked against the SHA-256 pinned there (a file that doesn't match is deleted and never used). After that they're read from there. Until they're in, or offline, the voice uses made-up sounds. Nothing is sent but the requests themselves | `voices` |
| You press *Install the … voice* under *Speak in* (Voice tab) and say Yes to Windows' permission prompt | Windows Update (Microsoft) | Windows itself (`Add-WindowsCapability`, run elevated) downloads and installs its free text-to-speech voice for that language, the same as Settings → Speech → Add voices. The app only starts it and reads back whether it worked | `voices` |
| You open *Download voices* under *Computer voices* (AI voices card, Voice tab), and press *Hear it* or *Download* on a voice there | `api.github.com`, then `github.com` → GitHub's release download server (`release-assets.githubusercontent.com`) | asks for this project's `piper-voices` and `kokoro-voices` releases and downloads their `catalog.json` (the list: each voice's name, language, quality, licence, and its files' size and SHA-256), kept only if it matches the SHA-256 GitHub lists for it, into `%APPDATA%\OnionBoard\computer-voices\cache\`. *Hear it* downloads that voice's few-second `.mp3` sample there, *Download* its zip (21-137 MB: the Piper voice model, its settings and its licence card) into `%APPDATA%\OnionBoard\computer-voices\piper\`; a Kokoro voice is its `.bin` (~0.5 MB), and the first one also brings the Kokoro model all of them share (`kokoro-model.zip`, ~92 MB: the model, its sound list and licence), into `%APPDATA%\OnionBoard\computer-voices\kokoro\` (removing the last Kokoro voice deletes the model). All only from `github.com/Onion-Alien/onion-board/releases/download/piper-voices/` or `.../kokoro-voices/`, HTTPS only, and each kept only if it matches the SHA-256 in the list (a file that doesn't match is deleted). Only the named files are taken out of a zip. The voice then reads your typed lines on your PC through the AI voices add-on's reader; nothing you type leaves your PC | `voices` |
| You press *Report on GitHub* in the crash window | `github.com`, in your own web browser | opens a new-issue page; the report is only put on your clipboard, and nothing is posted unless you paste it and submit | — (your browser) |
| You press *Send* in *Send feedback*, or *Send with the log* / *Send without it* in *Report a problem* (Bun's menu, the tray icon's menu, Settings → About, and the report buttons beside an error) | `onion-board-count.onion-alien.workers.dev` (this project's own server, on Cloudflare) | one HTTPS POST to `/v2/messages`: what you typed (at most 4,000 characters), your ticks, how to reach you if you filled that in, what the report is about (an add-on, the error's text), the app's version, the Windows version (`win11`) and a random report number. No ID of you or this PC; the server doesn't keep your IP address. *Send with the log* adds the app's version, Windows build, mic and headphone names, theme and sound route, this run's last crash report and the end of the app's log (at most 80 KB). *See what's in it* shows exactly that text first; your Windows user name, home folder, PC name and e-mail addresses are taken out, sounds, devices and programs can be named. Logs are deleted after 90 days | — (only when you press it; never in *Offline mode*) |
| You press *Join the Discord* (Settings → About, the tray icon's menu, the *What's new* window, the setup guide's last page, or the installer's last page), *Report a security issue* (Settings → About), *Open a GitHub issue* after sending a report, *Yes* to "Would you tell us why?" after uninstalling, or *Website* / *Source code* / *Licenses* (Settings → About) | `discord.gg` (the Onion Board Discord server), `tally.so` (the uninstaller's no-account form), `github.com` or `onionalien.com`, in your own web browser | opens that page with the app's version (and, for a GitHub issue, what you typed in the report and the error's text, never the log) filled in; the app sends nothing itself, and nothing is posted unless you submit it there | — (your browser) |
| While a module runs (e.g. live voice) | `127.0.0.1` only | module link, guarded by a random per-launch secret | — (this PC) |
| You turn on *Remote control* (Settings → Remote; off by default) | listens on `127.0.0.1` only (port 7474 unless you change it) | lets a Stream Deck, AutoHotkey or a script on this PC use the actions `/api/help` lists: list, play, queue, stop and pause sounds, switch category, the volume, mute you (Live / Muted) or your mic, the voice changer and a typed line in the computer voice, *Hear what they hear*, the instant replay, live speed / pitch / effects, who's listening, and the radio. Never files, other settings or anything outside the app. Every request needs the key shown in Settings. Unlike the sockets above the key survives restarts (a Stream Deck button has to keep working), so it's stored in `config.json`; it's never exported with a backup or logged, and *New key* replaces it. Requests for any other `Host` are refused and no CORS headers are sent, so web pages can't use it. The Onion Board Stream Deck plugin (`streamdeck/`) reads the port and key from `config.json` on this PC (never changes it) and only ever connects to `127.0.0.1` | — (this PC) |
| You click *Get AI voices* or *Update AI voices* (Voice tab) | `api.github.com`, then `github.com` → GitHub's release download server | asks for this project's `ai-voices` release (its title's version, its notes, and its add-on zip's download link and SHA-256), then downloads `AiVoices-module.zip` (about 40 MB: the add-on's code and its voice model; only from `github.com/Onion-Alien/onion-board/releases/download/`, HTTPS only) into `%APPDATA%\OnionBoard\updates\`, checks it against the SHA-256 GitHub lists for it and unpacks it into `%APPDATA%\OnionBoard\modules\ai-voices\` only if every file stays inside that folder. Its install then fetches `onnxruntime` and `numpy` from PyPI (the module row above). The zip is deleted afterwards. *Update AI voices* asks the same question and downloads only when the release is newer than the copy you have; if GitHub can't be reached it only runs the install again. While an AI voice runs nothing goes online: your mic goes to its helper over `127.0.0.1` and back | `addons` |
| You click *Get Pocket TTS* (Voice tab → AI voices → *Type in a clip's voice*) | `api.github.com`, then `github.com` → GitHub's release download server | asks for this project's `pocket-tts` release (its title's version, its notes, and its add-on zip's download link and SHA-256), then downloads `PocketTts-module.zip` (about 90 MB: the add-on's code and Kyutai's Pocket TTS speech model; only from `github.com/Onion-Alien/onion-board/releases/download/`, HTTPS only) into `%APPDATA%\OnionBoard\updates\`, checks it against the SHA-256 GitHub lists for it and unpacks it into `%APPDATA%\OnionBoard\modules\pocket-tts\` only if every file stays inside that folder. Its install then fetches `onnxruntime`, `numpy` and `sentencepiece` from PyPI (the module row above). The zip is deleted afterwards. Making a voice from a clip and reading lines with it never go online: the clip is read on your PC, a 24 kHz copy goes to the add-on's engine in your temp folder and is deleted straight after, and only the voice (numbers, not audio) is kept in `%APPDATA%\OnionBoard\voices\pocket-tts\` | `addons` |
| The AI voices add-on finds its voice model missing (its install step, `helper.py --download`) | the address in its `voices.json` (`model.url`, HTTPS only) | downloads the model zip and keeps it only if it matches the SHA-256 written there. Unused when the add-on came with its model (the normal case) | `addons` |
| You click *Get voice from a clip* or *Install voice from a clip* (Voice tab → AI voices) | `api.github.com`, then `github.com` → GitHub's release download server | asks for this project's `clip-voices` release (its title's version, its notes, and its add-on zip's download link and SHA-256), then downloads `ClipVoices-module.zip` (about 40 KB: the add-on's code and `pack.json`; only from `github.com/Onion-Alien/onion-board/releases/download/`, HTTPS only) into `%APPDATA%\OnionBoard\updates\`, checks it against the SHA-256 GitHub lists for it and unpacks it into `%APPDATA%\OnionBoard\modules\clip-voices\` only if every file stays inside that folder. Its install fetches `onnxruntime-directml`, `numpy` and `scipy` from PyPI (the module row above), then the voice model (about 860 MB in 25 MB chunks, only from the same release, each kept only if it matches the SHA-256 in `pack.json`, and every model file checked again once joined). Your clips and sounds never leave your PC: the add-on's helper says a sound in a clip voice on this PC, offline | `addons` |
| You import a voice model the first time (Voice tab → AI voices → *Import a model*, after ticking that you own the voice) | PyPI and `download.pytorch.org` via `pip`, then `huggingface.co` | the voice-import add-on's `requirements.txt` (CPU-only PyTorch, about 140 MB), then beatrice-trainer's model code (`__main__.py` and `LICENSE`, at one pinned commit, HTTPS only, each checked against its SHA-256 in `convert.py`). Your model file never leaves this PC: it's converted here, read with `torch.load(weights_only=True)` so a file that holds code is refused, not run | `addons` |
| You import your first RVC model (Import a model, a `.pth` or `.onnx`) | PyPI via `pip` (adds ONNX Runtime), then `github.com/Onion-Alien/onion-board/releases` | `rvc-shared.zip` from the `rvc-voices` release (about 230 MB: ContentVec, FCPE and RVC's model code, all MIT), HTTPS only, checked against its SHA-256 in `convert.py`. Your model never leaves this PC: a `.pth` is read with `torch.load(weights_only=True)`, so a file that holds code is refused, not run | `addons` |
| You click *Get the voice trainer* (Voice tab > AI voices > My trained voices) | `api.github.com`, then `github.com` → GitHub's release download server; then `pypi.org` / `files.pythonhosted.org` and `download.pytorch.org` (pip) | asks for this project's `voice-trainer` release and downloads `VoiceTrainer-module.zip` (under 1 MB: the add-on's code) the same way as *Get AI voices*: checked against the SHA-256 GitHub lists, unpacked into `%APPDATA%\OnionBoard\modules\voice-trainer\` only if every file stays inside it. Its install makes its own `.venv` and fetches PyTorch for CUDA from PyTorch's own package index and its other pinned packages from PyPI (about 3 GB), then downloads `BeatriceTrainer.zip` (the trainer and its pretrained weights, about 450 MB) from the same release (`train.py --download`) and keeps it only if it matches the size and SHA-256 in the add-on's `trainer.json`; nothing is unpacked outside its folder. Training and exporting a voice go nowhere: your clips stay in `%APPDATA%\OnionBoard\voice-training\` and the trainer's online quality check (UTMOS through `torch.hub`) is switched off | `addons` |
| You click *Get Onion Pocket* (the Pocket tab, or Settings → Add-ons) | `api.github.com`, then `github.com` → GitHub's release download server | the same as *Add Onion Watch to this tab* above, for the Onion Pocket project: its latest release, then `OnionPocket-module.zip` (only from `github.com/Onion-Alien/onion-pocket/releases/download/`, HTTPS only), checked against the SHA-256 GitHub lists for it and unpacked into `%APPDATA%\OnionBoard\modules\onion-pocket\` only if every file stays inside that folder. The zip is deleted afterwards | `addons` |
| You click *Check for updates* for Onion Pocket (the Pocket tab, or Settings → Add-ons), and *Update to …* when you click it | `api.github.com`; on the click, `github.com` → GitHub's release download server | the same release lookup as *Get Onion Pocket*: is its latest release newer than the installed one? Nothing else is sent, and nothing is downloaded until you click. Then the same checked download as above; the running copy is stopped and the new one started with your settings and key unchanged. If anything fails the old copy keeps running | `addons` |
| You install the Onion Pocket add-on and turn it on (on the Pocket tab → *Let phones on this Wi-Fi use it*; off by default) | listens on this PC's address on the local network only (port 7475 unless you change it); answers only local-network addresses (private / link-local), and never listens on a network Windows calls Public (a café's or a hotel's Wi-Fi), even if Windows Firewall would let it, nor on one whose kind Windows can't say (taken as Public, never as home): it checks when it starts and every 30 seconds after (an unreadable answer stops it the second time in a row) | serves the phone page and lets a phone on your Wi-Fi list, play, stop and pause sounds, change the volume and category, and mute you; never the mic, the voice changer or the replay. It has its own key, separate from *Remote control*'s, given to the phone in the QR code's `#fragment` (browsers never send that part); every request needs it, and an address that gets it wrong 5 times in a row is ignored for a minute. Onion Pocket 0.2.2 and newer never send the key itself: each request carries a one-time HMAC-SHA256 signature made with it (over the time, a random nonce and the request), taken once and only within 5 minutes of this PC's clock. Stored in `config.json`, never exported with a backup or logged; *Forget phones* replaces it. **Plain HTTP**: someone else on the same network who can read its traffic sees only one-time signatures (Onion Pocket 0.2.2+; older versions send the key itself), but someone who can change that traffic on its way could still take the key, so use it at home, not on public Wi-Fi. The page loads nothing from anywhere else (hash-only Content-Security-Policy, `connect-src 'self'`). Turning it on (or *Let it through Windows Firewall*) adds one inbound rule after Windows' admin prompt, which Onion Board itself asks for (`OnionBoard.exe --firewall-rule`, so the prompt names it): that port and this program, TCP, Private networks, local subnet only | — (this network) |
| You tick *Let my phone in with Tailscale* (the Pocket tab → *On mobile data*; off by default, and apart from the Wi-Fi switch above) | listens on this PC's address on your own Tailscale network only (the same port): the address has to be on Tailscale's own network adapter, checked when it starts and every 30 seconds after, and only that network's addresses are answered. Onion Board never starts, sets up or signs in to Tailscale: you install it yourself, and *Get Tailscale* only opens its download page in your browser | the same page, actions, key, signatures and lock-out as the row above. Tailscale encrypts what goes between the phone and this PC. Other people's devices can reach it only if you let them into your Tailscale network, and they'd still need the key. The first time either switch is ticked, Windows may ask to add the firewall rule above | — from Onion Board, nothing. Tailscale (your account with them, their terms) connects the two devices |
| You tick *Let my other devices connect too, with Tailscale* (Settings → Remote → *Remote control*; off by default, and only while *Remote control* itself is on) | listens on this PC's address on your own Tailscale network only (*Remote control*'s port, 7474 unless you change it): the address has to be on Tailscale's own network adapter, checked when it starts and every 30 seconds after, and only that network's addresses are answered. Onion Board never starts, sets up or signs in to Tailscale | everything *Remote control* can do from this PC (`/api/help` lists it) but reading this PC's clipboard, with the same key: *New key* replaces it for both. An address that gets the key wrong 5 times in a row is ignored for a minute. Plain HTTP inside Tailscale, which encrypts what goes between your devices. Other people's devices can reach it only if you let them into your Tailscale network, and they'd still need the key. Windows may ask whether to let Onion Board through its firewall. The switch is never exported with a backup | — from Onion Board, nothing. Tailscale (your account with them, their terms) connects the devices |
| The mic effect's set-up, repair or removal (its admin step) while SteelSeries Sonar is running | `127.0.0.1` only: SteelSeries GG's own local server (its address read from GG's `coreProps.json`; any other address is refused), then Sonar's | reads which devices Sonar's channels and mic use before the step restarts Windows' audio, and sets the same ones again after it (the restart drops them, and Sonar's mic would send only silence). Nothing else is read or sent | — (this PC) |
| While the app runs with SteelSeries Sonar's mic as its mic | `127.0.0.1` only, the same two servers as the row above | every 30 s while the mic works: which devices Sonar's channels and mic use; when the mic drops out and comes back within a minute (Windows' audio restarted, which makes Sonar move them), sets the same ones again if Sonar moved any. Nothing else is read or sent | — (this PC) |
| Always | a local named pipe (`OnionBoard.App`) | single instance: a second launch asks the first to come to the front. It only accepts that one request | — (this PC) |

To see it happen, Settings → Connection → *Network activity* lists every
connection the app makes or refuses while it runs (`soundboard/online/network/netlog.py`):
server, feature, why (what you did that caused it, or the app's own timer), route,
result, bytes, and the HTTP request line, answer and TLS
version where the app can read them (inside a radio or yt-dlp `https` tunnel it
can't). The list is kept in memory only (at most 1000 entries) unless you tick
*Keep a history between starts* there (or the installer's `/KEEPNETLOG=1`; off by
default): then each connection is also saved to
`%APPDATA%\OnionBoard\network-activity.jsonl` as it ends and listed again on the
next start (Clear empties it; unticking deletes it). The file keeps more than the
list shows, for *Totals*: up to about 10 MB (at 5 MB it moves to `.old`, and the
`.old` before it goes). It's never written to the
log or sent anywhere, and it never holds proxy passwords, the relay's secret, request
headers or bodies; query values whose names look like keys or tokens are masked.
`tor.exe`'s own connections to the Tor network and everything under *Not covered*
below aren't in it.

Certificates are always checked in full, against the roots Windows trusts. A new Windows can
lack a public site's root (it fetches one the first time its own programs need it), so the
fixed services in the table that the app itself talks to (GitHub, PyPI, Hugging Face, the Tor
Project, the sound store, Twitch, Radio Browser's station list, Community's sites…:
`_DOWNLOAD_HOSTS` and `_service_hosts` in `soundboard/online/network/nethttp.py`) are then
checked once more with Mozilla's list of public roots (`certifi`) as well. The AI voices, clip
voices, voice import and voice trainer add-ons fetch their models from GitHub or Hugging Face
in a process of their own: that one download is given both lists too (`SSL_CERT_FILE`). A
certificate that neither list vouches for, one for another name or one that's out of date is
refused. An address you typed or a radio station's own stream never gets that second check, nor
does a download started while the app goes through a proxy or Tor.

### The mic set-up log

When the mic effect can't be put on your mic, or Windows won't run it there, the app sends one log so we can see why. **This is not anonymous in the way the count is:** it names your mic and its device, because a driver is usually what's wrong.

- **What's in it:** the app's version; Windows' build and edition, and how long ago that version was put on; the kind of processor (x64 or ARM); your mic's name, how it's connected, its hardware model id (not its serial number) and its driver's name and version, which kinds of stream that driver says it makes, how long ago that driver was put on, how long ago the mic's effect settings and the app's own notes on them last changed; the mic's effect settings at each stage, with the names of other effects on it; the effect file's size, hash and access rights; what Windows' Code Integrity, AppLocker, Defender and application logs say about the effect; crashes of Windows' audio engine in the last week: when, in which file, how long it had run, whether the mic effect was in it or running, and the names of the effects loaded in it; Smart App Control and memory integrity on or off; the names of your virus scanners and of non-Windows files loaded in the audio engine; what Windows answered when the mic was opened, Windows' microphone access settings (on or off, and how long ago each was set) when it refused, and whether any sound came from it (how much, never the sound); whether the app itself listens to that mic or another one, and how long ago its last sound came; how many copies of the app run, how long ago this one and Windows started, and whether Windows is shutting down; each step's timing; the effect's own log.
- **What isn't:** your user name, home folder, PC name and e-mail addresses are taken out before it's sent. No sounds, no audio, no install ID: it can't be linked to the daily count. The server keeps a salted hash of your address (to limit how many it takes), never the address.
- **Who sees it, how long:** only the project's owner, through a password-protected page. Deleted after 90 days.
- **Switching it off:** untick *Count me in*, or use Offline mode. A copy running from source never sends one. The code: `engine/mic/micdiag.py`, `soundboard/online/services/micreport.py`.

### The anonymous usage count (*Count me in*)

On for new installs, off for copies installed before it existed; untick it in the
installer or Settings → Privacy & security (feature switch `usage_stats`). It only
runs in the installed app: a copy running from source never sends it.

**When:** once a day (the first start on a new day on your PC's clock, or a whole day
since the last one), 60 s after start, and checked every 6 hours for an app left
running; also once when you click *Update now*, and once at the end of a new install
(below). And when you close the app, what waits
for the next count (tabs opened and features used since the last one, one-off and problem
events, `run.end`) goes then, so a last day of use isn't lost: the same
names the next count would send (and `first-start` if the app is closed before its
first daily count, marked `at_quit`), never the daily count itself. With them goes a
`closing` event: the same buckets and fixed names as the daily count (below), as they are
then, and the features set up since it. The close waits
2 s at most (if it can't send, they wait for the next count as before).

**Where and how:** one HTTPS POST to `onion-board-count.onion-alien.workers.dev/v2/events`,
this project's own server, on Cloudflare. Versions before this one send to GoatCounter
(`onionalien.goatcounter.com`) instead until they update, and the website still counts
its visits and downloads there, without cookies and without your IP address.

**What the server keeps:** one row per send: when it arrived and the message below. It
doesn't keep your IP address, country or anything else about the connection. Cloudflare
sees the address like any site host does. The server uses a salted hash of it for a moment
to stop one address flooding it, and doesn't store that either. Rows are removed 90 days
after they arrive, once they've been copied into the project's own stats.

**Can someone fake a count?** Yes. It takes no key, because a key in a public app would
stop no one (the old GoatCounter key could be copied too). The server only takes fields
made of letters, numbers and a few marks, at most 100 events a request, 30 sends a minute from
one address and a fixed number of sends a day, so a flood can at worst spoil or stop a day's count.

**Always in it:** the format's number, `board`, the version, the system (`win11`, `win10`,
`win-older`, `linux` or `other`), a short tag (`u-` and 12 letters of a hash of a random ID,
`stats_id` in `config.json`, which itself stays on this PC) and a random ID for this start of
the app (`r-` and 12 letters, see below). The tag lets one person count once and shows how
each person uses the app over time (which tabs, which versions, whether they come back, where
they stop), only to fix errors and see which features need work. It isn't tied to your name,
account or anything else about you. An opt-out has neither ID, and Send feedback's picks go
with a one-off tag and no run ID.

**How it's written:** a send is a list of events, each with a name, a level (`error`, `warn`
or `info`), a time rounded to 10 minutes, how many times when it's more than once, and fields:

```json
{"name": "error", "level": "error", "t": 1762500000, "count": 3,
 "seq": 7, "since_start_s": 84.2,
 "ctx": {"screen": "sounds", "lite": true, "route": "mic", "mem": 60, "addons": ["onion-watch"]},
 "attrs": {"version": "2.9.0", "type": "KeyError", "file": "engine/playback/engine.py",
           "line": 1090, "func": "play", "stack": ["soundboard/core/app.py:100:main",
                                                   "engine/playback/engine.py:1090:play"],
           "trace": ["soundboard/core/app.py:100:main", "numpy.core.fromnumeric:42:sum"],
           "thread": "MainThread"}}
```

Timing never makes the time finer than 10 minutes. Instead, an event that happened during
this start of the app says its place in it (`seq`: 1, 2, 3...) and how many seconds after
the app started it happened (`since_start_s`), so one run's events can be read in order
and how long things took can be seen. An event that waits in `config.json` for a later
start says which start it came from (`from_run`, the random ID below), and so does a
crash or freeze report the last start saved but never got to count. When the app was
updated in between, it also says the version it came from (`version` in its fields, or
`unknown`), as the send itself carries the new one. None of these go
with an opt-out or Send feedback's picks. Errors and warnings (and `run.ready`, `run.end`)
also say what the app was doing, as `ctx`: the tab on screen (`screen`), whether Lite mode
was on, where sounds go (`route`), how full the PC's memory was in tens of percent (`mem`)
and the add-ons loaded (`addons`, names from a fixed list). Nothing else: never a sound,
device, window title or path.

The lists below use a short form for each: `used/voice-changer` is a `feature.used` event (or
`feature.on` for something set up) with `feature: voice-changer`, `tab/radio` is `tab.opened`
with `tab: radio`, `first-start/heard-reddit` is `first_start` with `heard: reddit`, the
buckets such as `sounds/11-50` are fields of the one `daily` event, and
`crash/<version>/<type>@<line>` is a `crash` event with the fields above.

**Once-only events:**

- A new install with *Count me in* ticked: `installed`, sent by the installer's last
  step (it runs `OnionBoard.exe --usage-count on`; the installer waits at most 5 s, and
  not in Tor mode). It carries the same random ID the app's first start then uses, so an
  install that never starts can be told apart. Never for an update, a reinstall over an
  existing copy's settings, or a silent install.
- The very first send: `first-start` (`first-start/heard-<where>` if you picked where you
  heard about the app on the installer's last page: YouTube, Reddit, Google, a friend,
  or a short name you typed under Other. YouTube, Reddit and Google have an optional box
  for which channel, subreddit or search, sent as words with dashes, such as
  `heard-youtube-somechannel`; a typed answer that looks like an email address, a link
  or a number is dropped, not sent).
- *Update now* sends `update-now/<from>-to-<to>`, and the first start of a new version
  (however it was installed) `updated/<from>-to-<to>`, so an update that didn't finish
  can be told apart.
- A new install's first steps, once each, when they happen: `step/added-sound`,
  `step/played-sound`, `step/sent-to-others` (one played while something carries your
  sounds to others: the mic effect, a cable or a device; a copy counted before these
  existed never sends them), and switching on a tab a new install starts without:
  `step/added-radio-tab`, `step/added-apps-tab`, `step/added-triggers-tab`.
- Events that couldn't be sent yet wait in `config.json` (`stats_events`) for the next
  send. So does what the app sends as it closes, any send that got no answer, and a
  once-only event, a feedback pick or a thumb (with what was typed under it) that the
  server was too busy for or that couldn't reach it (`stats_unsent`): it's sent again
  exactly as it was, so it can be told from a new one. At most 6 once-only ones wait. Picks
  and thumbs have no run ID, so one that may have arrived is dropped instead, and so is any
  the server says it can't accept. An opt-out and
  an uninstall are never kept, and what waits when the count is switched off is never sent.

**The daily count also says, each as a bucket or a name from a fixed list:**

- the tabs you opened since the last one (`tab/sounds`, `tab/radio`…: names only,
  nothing about what you did there);
- how long ago it was installed (`age/day-1`, `age/days-2-7`, `age/days-8-30`,
  `age/days-31-plus`);
- where your sounds go (`route/mic`, `route/cable`, `route/device`, `route/off`);
- how many sounds your board has and how many you played since the last one
  (`sounds/…` and `played/…`: `0`, `1-10`, `11-50` or `51-plus`);
- how long the app was open since the last one (`open/under-15m`, `15m-1h`, `1-3h`,
  `3-8h` or `8h-plus`; added up every 5 minutes while it runs, never the times of day,
  and a sleeping PC doesn't count);
- how many sounds you fetched from a link or a web search (`downloads/0`, `1`, `2-5`,
  `6-20` or `21-plus`) and how many times you started it (`launches/0`, `1`, `2-5` or
  `6-plus`) since then;
- the system (`os/win11`, `os/win10`, `os/win-older`, `os/linux` or `os/other`: never
  the exact version) and the app's theme (`theme/dark`: a built-in theme's name, else
  `other`);
- the language the app is showing and whether you picked it in Settings
  (`lang/de/picked`; `lang/en/default` when you haven't picked one) and Windows' own
  display language, as one of the languages the app comes in (`lang-windows/de`, `en`
  when none fits): language codes only, never your region or other locale settings;
- how many of Settings > Achievements you've earned (`achievements/0`, `1-2`, `3-5`,
  `6-10`, `11-20` or `21-plus`) and their score (`ach-score/0`, `1-50`, `51-150`,
  `151-400`, `401-1000`, `1001-2000` or `2001-plus`);
- **which features you used or have set up since then**, as `used/<name>`: only the
  names in `FEATURES` in `soundboard/core/reports/usage.py`, each with how many times since the last
  send, never what you did with them. Some examples by area:
  - tabs: `used/more-tabs-opened`, `used/more-tabs-added-radio`, `used/more-tabs-closed`,
    a tab hidden from its right-click menu (`used/tab-hidden-voice`), Ctrl+1 to 9 or
    Ctrl+Tab (`used/tab-keys`), scrolling with the wheel pressed (`used/middle-scroll`);
  - the tabs the first start began with, as one of a few names (`used/use-normal`: no
    extra tabs, `use-streamer`: Apps, `use-games`: Triggers, `use-all`: Radio, Apps and
    Triggers, `use-custom`: any other mix, or `use-skipped` when the guide was closed
    before its last step), the setup guide closed on a step, its send step skipped, or
    finished with or without your sounds going out (`used/setup-closed-mic`,
    `setup-closed-headphones` from older versions, `setup-closed-send`,
    `setup-closed-last`, `setup-skipped-send`, `setup-finished`,
    `setup-finished-not-sending`), the box after it that sets the mic up
    (`used/mic-later-install`), its *Set up Discord* ticked (`used/setup-discord`),
    the Setup tab's *Step-by-step guide* (`used/setup-guide-opened`);
  - Bun's first-run tour of the empty board shown, searched from, a first sound added
    (`tour-files` in the version for Offline mode), put off, or ended by an error
    (`used/tour-shown`, `tour-searched`, `tour-added`, `tour-files`, `tour-skipped`,
    `tour-failed`; `tour-ignored` from
    older versions; never what was searched);
  - a tab's quick how-to the first time it's opened, shown, done, put off or ended by
    an error (`used/tour-radio-shown`, `tour-radio-done`, `tour-radio-skipped`,
    `tour-radio-failed`, the same for
    `apps`, `triggers`, `voice` and `store`), and two put off quickly, which switches
    the rest off (`used/tours-quit`);
  - sounds from the web: the site (`used/dl-youtube`, `dl-tiktok`, `dl-soundcloud`,
    `dl-instagram`, `dl-x`, `dl-reddit`, `dl-twitch`, `dl-myinstants` or `dl-other`), a
    pasted link or a search pick (`used/dl-link`, `dl-search`), *Add as sound* or *Play
    once* (`used/dl-add`, `dl-play`), the download queue (`used/dl-queue`), a pick
    already in your Sounds (`used/dl-already-have`), a download that started from its
    card's look-up made ahead (`used/dl-ahead`), the sites a download failed on
    (`used/dl-failed-youtube`…) and one word for why (`dl-failed-why-403`,
    `dl-failed-why-home` for a site whose name led to this PC or the home network…),
    a song that had to wait for a slow drive (`used/song-waited-for-drive`: never which),
    the download bar's Cancel, Retry and one-line view
    (`used/dl-cancel`, `dl-retry`, `dl-bar-small`), *Show more* under search results
    (`used/search-show-more`), and a downloaded sound's *Open on…*, *Copy link*,
    *Details* and its info deleted (`used/source-open`, `source-copy-link`,
    `source-details`, `source-deleted`): never the link, its title or what you searched;
  - FFmpeg: *Get FFmpeg* clicked or failed, got by itself or that failing, a file that
    needed it, a copy that won't start and one working again after a failure
    (`used/get-ffmpeg`, `get-ffmpeg-failed`, `get-ffmpeg-auto`, `get-ffmpeg-auto-failed`,
    `needs-ffmpeg`, `ffmpeg-broken`, `ffmpeg-recovered`; a yes/no marker stays locally
    until it works), and how else getting it ends: it worked, *Stop*, not allowed by your
    settings, the app closed meanwhile, still going after 5 minutes, or links that needed
    it downloaded again (`used/ffmpeg-got`, `get-ffmpeg-stopped`, `get-ffmpeg-held`,
    `get-ffmpeg-cut`, `get-ffmpeg-slow`, `dl-after-ffmpeg`);
  - the mic effect: put on by a click, put back by itself or updated, No at Windows'
    admin prompt, a set-up or fix-by-itself that failed, not working when its wait ran
    out, Windows having taken it off (`used/mic-effect-on`, `mic-effect-fixed`,
    `mic-effect-updated`, `mic-effect-said-no`, `mic-effect-failed`,
    `mic-effect-fix-failed`, `mic-effect-no-load`, `mic-effect-taken-off`), that the mic it
    went on is a virtual one another app makes (`mic-effect-on-virtual`), or the one it
    didn't start on, and whose as a word from our own list (`mic-effect-on-virtual-<app>`,
    `mic-effect-code-8-on-virtual-<app>`: `nvidia-broadcast`, `voicemod`, `audiorelay`,
    `krisp`, `easeus`, `steam`, `droidcam`, `mixline`, `maono`, `rtx-voice`, `ivcam`,
    `virtual-desktop`, `iriun`, `asus`, `sonar`, `voicemeeter`, or `other` for any other
    one: never its name), why it
    wasn't working when the wait ran out as one word (`mic-effect-no-load-<why>`:
    `off-route`, `wiped`, `not-on`, `no-stream`, `not-running`), Windows not running it
    on an open mic, why as one word, and it running again
    (`mic-effect-not-running`, `mic-effect-not-running-<why>`: `sac` (Smart App Control
    is on), `arm-pc` (an ARM processor), `clarity` (Voice Clarity), `enh-off` (Audio enhancements off), `never-ran`
    or `stopped` (none of those: it never ran on this PC, or it did before);
    `mic-effect-ran-again-repair` or `-itself`; `mic-effect-cable-instead`: the virtual
    cable carries the sounds until it does), and why a
    set-up or fix failed as one word (`mic-effect-failed-<why>` /
    `mic-effect-fix-failed-<why>`: `unanswered` (the admin prompt left open),
    `no-start`, `stuck`, `silent`, `no-helper`, `no-mic`, `no-mic-off` (unplugged or
    switched off), `no-mic-unsure` (two mics with names alike), `no-mic-gone` (not known
    to Windows), `no-effect`, the admin step's
    exit code as `code-1` to `code-6`, `code-8` (the effect didn't start on the mic) and
    `code-9` (a mic stopped opening), `arm-pc` (an ARM processor), or `code-other`), and for exit code 1 which part
    of the admin step stopped and what Windows said, as words read from its log
    (`mic-effect-code-1-at-<part>`: `register`, `mic-settings`, `ring`, `files`, `audio`,
    `rights`, `other`; `mic-effect-code-1-<what>`: `denied`, `in-use`, `missing`,
    `other`, and Windows' error number as `err-2`, `err-3`, `err-5`, `err-32`, `err-33`,
    `err-87`, `err-1224`, `err-1314`, `err-other` or `err-none`), and for exit code 6
    which of Windows' audio services wouldn't stop (`mic-effect-code-6-<which>`:
    `audio`, `builder`, `both`, `other`), a Windows setting that stopped it, undone by
    itself (`mic-effect-unblock-clarity`: Voice Clarity, `mic-effect-unblock-enh-off`:
    Audio enhancements switched off), that a card said the mic needs one click on Repair,
    and that click (`mic-repair-told`, `mic-repair-told-clicked`), and the check after a set-up: its quiet test sound
    heard in the mic, missing or no telling (`mic-probe-heard`, `-missing`, `-unsure`),
    and another app's mic silent since then, back after Voicemeeter was told to restart
    its audio, or no telling (`mic-probe-app-cut-off`, `-restarted`, `-unsure`): never the
    message, the mic's name or anything recorded; Settings' *Audio recovery* (`used/recovery-repair`, `recovery-remove`…, `recovery-said-no` for No to Windows'
    prompt, and `recovery-failed` with its reason word: `recovery-failed-code-8`,
    `-unverified`, `-leftovers`, `-not-removed`, `-error`…; never the message);
  - Onion Board's own update cancelled, failing to download or to start, its *Copy
    error*, *Later*, one that didn't finish, one installing itself as the app started
    (`used/update-cancelled`, `update-download-failed`, `update-install-failed`,
    `update-copy-error`, `update-later`, `update-didnt-finish`, `update-auto`), *Repair* on the
    card about a missing or damaged file of its own (`used/app-repair`), the version clicked
    for What's new (`used/whats-new`), a restore point saved before an update and one put back
    (`used/restore-point-update`, `restore-point-used`); and for any update that failed
    (the app, one of our add-ons, yt-dlp): which one, the version it was going to, the step
    (`lookup`, `download`, `launch`, `swap`…) and why as one word from a fixed list
    (`http-timeout`, `disk-full`, `cert`, `process-locked`, `av-blocked`…; an add-on's download you
    stopped is `cancelled`, or `cancelled-stuck` when nothing had arrived for 10 seconds),
    never the message or a path;
  - add-ons: one set up, failing to (and at which step, from a fixed list:
    `addon-failed-live-voice-pip`, `-download`, `-timeout`…; never the error itself),
    repaired, a Python got for it or that failing
    (`used/addon-installed-ai-voices`, `addon-installed-live-voice`,
    `addon-installed-clip-voices`, `addon-installed-pocket-tts`, `addon-installed-voice-import`,
    `addon-installed-voice-trainer`, `addon-failed-…`,
    `addon-repaired`, `addon-got-python`, `addon-python-failed`; another add-on is
    `other`); the Triggers tab's *Add Onion Watch* window shown, Add clicked or closed
    (`used/watch-prompt-shown`, `watch-prompt-get`, `watch-prompt-closed`) and which
    kinds of trigger and options are set up and which of its buttons were used
    (`used/triggers-mode-colour`, `used/triggers-pack-import`…: never the triggers,
    pictures or windows themselves);
  - the rest of the app: the Voice tab's tabs and *Speak in* (`used/voice-tab-fx`,
    `voice-tab-ai`, `voice-tab-speak`, `voice-tab-mixes`, `translate-on`),
    `used/voice-changer`, `used/youtube`, a radio station played or one that wouldn't
    play and the station list not loading (`used/radio-played`, `radio-failed`,
    `radio-list-down`: never which station), the Apps tab's cards or sections dragged
    and categories added, renamed or deleted (`used/apps-reorder`,
    `apps-category-added`…), Settings' search used and one that found nothing
    (`used/settings-search`, `settings-search-nothing`: never what was typed), the mini
    player's mic switch (`used/mini-mic-mute`), a pad's Effects tab and a picture from a
    file or a link (`used/pad-effects`, `pad-picture-file`, `pad-picture-link`), Edit
    sound opened, saved (`edit-opened`, `edit-saved`, `edit-advanced-saved`, `edit-copy`),
    its summary's × or a preset used (`edit-summary-off`, `edit-preset`) and which of its
    settings a save changed, by name only (`edit-name`, `edit-hotkey`, `edit-trim`,
    `edit-speed`, `edit-knobs`, `edit-eq`... the list in `usagenames.EDIT_SETTINGS`), its
    Undo / Redo, its player, the waveform clicked to seek or zoomed, a splice marked,
    played on its own or splices combined into a new pad or this one (`edit-undo`,
    `edit-redo`, `edit-player`, `edit-wave-seek`, `edit-wave-zoom`, `edit-splice-marked`,
    `edit-splice-play`, `edit-splices-new`, `edit-splices-replace`: never the times or
    the sound), *On Air* switched off or on, a line of its card clicked and one of its
    groups folded or opened (`used/on-air-off`, `on-air-on`, `on-air-line`,
    `on-air-fold`), a file import stopped, one that skipped files or one with sounds
    already on the board (`used/import-stopped`, `import-skipped`, `import-dupes`), *Pause*, *Stop all* and the taskbar
    preview's buttons (`used/pause`, `stop-all`, `taskbar-buttons`), the pop-up saying
    unticking *Others hear it* can't mute your mic yet and its *Set it up*
    (`used/mute-warning-shown`, `mute-warning-setup`);
  - voices: the voice changer's groups, a voice starred, *Make it yours*, *Randomize*,
    starting from a voice or turning a dial (`voice-edit-starter`, `voice-edit-dial`),
    *Save as a voice*, a voice's recordings that came from GitHub because our site couldn't
    give them, and why as one word (`used/voice-sounds-backup-stalled`, `-timeout`, `-tls`…),
    and a share code copied or imported (`used/voice-group`,
    `voice-favorite`, `voice-tweak`, `voice-random`, `voice-saved`, `voice-code-shared`,
    `voice-code-imported`), and AI voices switched on, a group picked, a voice starred,
    *Hear it* and one of your own made (`used/ai-voice`, `ai-voice-group`,
    `ai-voice-favorite`, `ai-voice-hear`, `ai-voice-made`), and which voice was switched
    on when it's one that comes with the app, by its name there (`used/voice-used-robot`,
    `ai-voice-used-bear`); a voice you made or imported only as `voice-used-own` /
    `ai-voice-used-own`: never its name, its settings or its code;
  - *Describe a voice*: Google Gemini refused the request in its new form and answered the
    older one (`used/voice-describe-older`), the AI service was busy and answered after a
    wait (`voice-describe-waited`), or Gemini's lighter model answered because the usual
    one stayed busy (`voice-describe-lighter`): never your words or the key;
  - computer voices to download: the list opened, a voice heard, downloaded or removed,
    a downloaded voice's card picked and *Get AI voices* from the list
    (`used/computer-voices-list`, `computer-voice-hear`, `computer-voice-download`,
    `computer-voice-remove`, `computer-voice-card`, `computer-voices-get-addon`): never
    which voice;
  - *Free packs* opened, a sample heard and which built-in pack was added
    (`used/packs-opened`, `pack-heard`, `pack-added-memes`, `-gaming`, `-tv-movies`,
    `-anime`, `-sports`, `-streamer`, `-esports`, `-general`, `-podcast`, `-halloween`,
    `-gm-starter`, or `-other` for a newer one), a pack's *Add* pressed by the same
    names (`used/pack-started-memes`…), a download failing and a links pack's missing
    sounds asked for again later (`used/pack-failed`, `pack-links-try-later`: never
    which sounds; why it failed is `failed`, below); a voice server's card clicked and
    which kind was added (`used/voice-server-card`, `voice-server-added-kokoro`,
    `-alltalk`, `-openedai`, `-other`: never its address or voices); Edit sound moving
    on to the pad that started playing (`used/edit-followed`); a colour from the colour
    wheel (`used/custom-colour`: never the colour); Settings' *Show advanced* and which
    of its pages were looked at (`used/settings-advanced`, `settings-page-audio`,
    `settings-page-privacy`…); yt-dlp's *Update now*, *Reinstall*, *Force update* and
    one failing (`used/ytdlp-update`, `ytdlp-reinstall`, `ytdlp-force`, `ytdlp-failed`:
    never the error); the mic card asking whether your headset is plugged in or on
    (`used/mic-unplugged`) or saying no sound comes from your mic (`mic-silent`, `mic-no-sound`,
    `mic-silent-after-setup`), sound coming after that (`mic-silent-back`,
    `mic-no-sound-back`), and a mic that worked going silent for a while (`mic-silent-later`):
    never the mic's name or what it hears; how the setup guide's mic test went when its
    step was left (`used/mic-test-heard`,
    `mic-test-silent`, `mic-test-quiet`, `mic-test-no-sound`, `mic-test-no-open`, `mic-test-no-mic`, or `mic-test-blocked` when
    Windows' microphone privacy switch keeps apps off it: never the mic's name); a sound played at 0% Sounds volume and its *Set to 100%*
    (`used/sound-vol-0`, `sound-vol-0-fixed`); a hotkey that was refused
    (`used/hotkey-refused`: never which key); a Live controls setup picked for sounds,
    the radio or programs, one that speaks in another language, *Not now* on its "this
    may take a while" question, and one cancelled while it got ready
    (`used/live-setup-sounds`, `live-setup-radio`, `live-setup-apps`,
    `live-setup-language`, `live-setup-said-no`, `live-setup-cancel`: never the
    setup's name or the language); a Voice tab setup
    saved or renamed (`used/voice-setup-saved`, `voice-setup-renamed`); the *Up next*
    list opened (with nothing waiting too) and cleared, a row played now or dragged
    (`used/upnext-opened`, `upnext-opened-empty`, `upnext-cleared`, `upnext-play-now`, `upnext-reordered`); the Live switch's
    "muted a long time" ring shown (`used/muted-ring`); the tray's Voice changer menu
    used (`used/tray-voice-toggle`, `tray-voice-pick`: never which voice); the answer to the first close's question (`used/close-ask-keep`, `close-ask-quit`); *What's new*
    shown after an update and its Settings button (`used/whats-new-shown`,
    `whats-new-page`); which of Bun's games opened (`used/egg-game-pong`, `-dodge`,
    `-homerun`, `-whack`, `-other`); the Store tab's *New* or *Trending* order and a category
    picked (`used/store-sort-new`, `store-sort-trending`, `store-category`: never which
    category);
    a My setups share code copied (`used/setup-code-shared`: never the setup); the
    control API or a phone remote add-on answering a request (`used/remote-used-api`,
    `remote-used-phone`: never what it asked), and which part of the app a phone remote's
    button was for (`used/phone-pads`, `phone-queue`, `phone-replay`, `phone-sound`,
    `phone-voice`, `phone-radio`, `phone-apps`, `phone-setups`, `phone-hotkeys`: never the
    sound, the station, the app or the words); a control API chat command or alert
    carried out (`used/api-chat-command`, `api-alert`, `api-alert-donation`: never the
    viewer's name, the message or the amount); a rare loading screen (`used/splash-gold`,
    `splash-ice`, `splash-galaxy`, `splash-rainbow`), Bun or Hoot clicked into talking
    (`bun-talk`, `hoot-talk`); the note that hotkeys can't reach a game run as admin and
    its *Restart as admin* (`admin-game`, `admin-restart`: never the game); the red
    "didn't work" card's *Try again* and *Report a problem* (`oops-retry`,
    `oops-report`); the Community tab's "store's down" or "down for maintenance" page and
    a web search's site being down (`store-down`, `store-maintenance`,
    `search-site-down`), and the site a web search or a pasted link failed on
    (`search-failed-on-youtube`…, `link-failed-on-youtube`…: its name, or `other`, never
    the search or the link); the setup guide's "almost done" note, the virtual cable's "only
    if you need it" box and its mic button (`setup-wait-note`, `cable-confirm`,
    `cable-confirm-mic`); the virtual cable removed from the Setup tab, or that failing and
    why as one word (`cable-removed`, `cable-remove-failed`, `cable-remove-failed-<why>`:
    `no-setup` (VB-Audio's setup program isn't there), `declined` or `unanswered` (the
    admin prompt), `no-start`, `unfinished`, `still-there` or `error`); the Voice tab
    saying no mic is open, a voice bar chip's close button, a background sound heard before adding it, the
    mini player's *Full board*
    (`voice-no-mic`, `voice-chip-off`, `voice-background-hear`, `mini-full-board`); the
    Voice tab's *Voices* switch and a voice bar chip clicked on or off (`voices-master`,
    `voice-chip-toggle`); a
    deleted category's *Undo*, and the "you're muted" note on a sound and its *Go live*
    (`category-undo`, `muted-note`, `muted-go-live`: never which category or sound);
    *Live controls* opened and something changed in it, on the Sounds tab, the radio
    or the programs (`used/live-opened-sounds`, `live-changed-radio`…), which of its
    controls or presets (`used/live-speed`, `live-pitch`, `live-keep-pitch`,
    `live-redline`, `live-repeat`, `live-reset`, `live-fx-bass`, `live-fx-reverb`…,
    `live-preset-canyon`…: never the values), and a preset of your own updated or put
    back after a change (`live-mine-updated`, `live-mine-reset`: never its name); an
    achievement earned, by its name in the
    fixed list (`used/ach-first-blood`, `ach-golden-bun`…) and the page's filters used
    (`used/achievements-filter`); Connect Twitch clicked or failing, and a chat line or
    another event coming in from Twitch (`used/twitch-login`, `twitch-login-failed`,
    `twitch-chat`, `twitch-event`: never the channel, viewer or message), its guide and
    *Copy AI prompt* (`twitch-guide`, `twitch-prompt-copied`); the Lite mode hint on a
    slower PC and its *Turn on* (`lite-suggested`, `lite-suggested-on`); a Voice tab
    recording or an Apps tab saved clip played, sent through the mic, added to Sounds,
    copied or deleted (`used/voice-rec-play`, `voice-rec-mic`, `saved-clip-add`…: never
    the recording); a voice searched for (`used/voice-search`: never the words); the
    Stream Deck plugin answered (`remote-stream-deck`); *Play next* on a Community card
    (`store-play-next`); *Reset effects* in Edit sound (`pad-effects-reset`); the app
    started again by Windows after it crashed or hung (`crash-restarted`); a start that found
    one of the app's own files missing, and back a moment later (`start-file-back`); the onion on
    Settings > About poked, eating the window, or given back early (`egg-onion-poked`,
    `egg-onion-eaten`, `egg-onion-please`); *Star Onion Board on GitHub* in Settings >
    About (`github-star`);
  - and every day they're set: *Remember where it came from* off, own Apps categories,
    the side menu kept shut, a proxy, Tor or Offline mode, the playing sound's picture
    behind the board, the mic helper set up or switched off, and any sound set to play
    other than one at a time (`used/source-off`, `apps-own-categories`, `rail-shut`,
    `net-proxy`, `net-tor`, `net-offline`, `playing-bg`, `mic-helper`, `mic-helper-off`,
    `press-overlap`, `press-toggle`, `press-solo`, `press-queue`: never the proxy's
    address or which sounds); the Sounds or Apps tab shown as a list, the Voice tab's Advanced cards, hotkeys set not to reach the
    game, a key for a voice, an auto push-to-talk key, the voice leveler off, and a sound
    with a voice (or an AI voice) laid over it (`used/view-list-sounds`,
    `view-list-apps`, `hotkeys-share-off`, `voice-hotkeys`,
    `auto-ptt`, `voice-leveler-off`, `sound-voice`, `sound-ai-voice`: never the key,
    the voice or which sounds); the voice changer's Background on, and with board
    sounds in it, a category hidden from *All*, and the control API's chat commands and
    alerts set up (`used/voice-background`, `voice-background-sounds`,
    `hidden-from-all`, `api-chat-rules`, `api-alerts`: never which sounds, category,
    commands or alerts); the themes' Plain look instead of Textured
    (`used/textures-off`); Lite mode on and *Use less CPU* picked on or off by hand
    (`used/lite-mode`, `light-voice-on`, `light-voice-off`); this PC having an ARM
    processor, where the mic effect can't run (`used/arm-pc`), and the mic card saying so
    (`used/mic-arm-pc`); Twitch connected
    (`used/twitch-connected`: never the account); the achievement pop-ups and their
    chime on (`used/achievement-popups`, `achievement-chime`);
  - the in-game overlay: its editor opened and its layout changed, a view or preset
    added, copied or deleted, a category put in a preset or taken off, a layout added from
    Community or a share code, shared to one or the other, or that failing
    (`used/store-overlay-added`, `store-overlay-shared`, `store-overlay-failed`,
    `overlay-code-imported`, `overlay-code-shared`, `overlay-code-failed`: never the layout or
    its name), opened with a gamepad, which of
    its added buttons were pressed (`used/overlay-editor-opened`, `overlay-laid-out`,
    its window resized, all of it made bigger or smaller, or a number typed in its editor:
    `overlay-window-sized`, `overlay-scaled`, `overlay-numbers-typed`,
    `overlay-card-size`, never the numbers,
    `overlay-view-added`, `overlay-preset-added`, `overlay-gamepad`,
    `overlay-do-random`…), and whether you have presets, more views, your own layout, hold
    to show or a hotkey on a gamepad (`used/overlay-has-presets`, `overlay-has-views`,
    `overlay-has-layout`, `overlay-has-window`, `overlay-hold`, `gamepad-hotkeys`): never their names, sounds or
    keys; which of its settings aren't the default: colours, position, monitor, size,
    opacity, hidden parts, number keys, staying open after a sound and hiding by itself
    (`used/overlay-colours`, `overlay-position`, `overlay-monitor`, `overlay-size`,
    `overlay-opacity`, `overlay-hidden-parts`, `overlay-keys`, `overlay-stays-open`,
    `overlay-autohide`), and whether anything about it is changed at all
    (`used/overlay-customised`): never what they're set to;
  - Edit sound's cuts, lock, *History* and splice names (`used/edit-cut-out`,
    `edit-cut-back`, `edit-cut-deleted`, `edit-cut-delete-failed`, `edit-locked`,
    `edit-unlocked`, `edit-history-opened`, `edit-history-restored`,
    `edit-splice-named`: never the name), sounds combined (`used/combine-sounds`,
    `combine-failed`), an autoplay's own picture (`used/autoplay-picture`,
    `autoplay-picture-failed`), an autoplay's Up next list opened, a row played now,
    taken out or dragged (`used/autoplay-upnext-opened`, `autoplay-upnext-play-now`,
    `autoplay-upnext-removed`, `autoplay-upnext-reordered`: never which sound); one song
    faded into the next, and *Fade between songs* being on (`used/song-fade`,
    `song-fade-on`: never which songs or how many seconds);
  - another site picked in Community and what didn't load (`used/store-site-freesound`…,
    `store-site-failed-freesound`…, `store-list-failed`, `store-get-failed`: never what
    you searched), the Twitch card's rules saved, removed or tested, its chat rules saved
    and *Disconnect* (`used/twitch-rule-saved`, `twitch-rule-removed`,
    `twitch-rule-tested`, `twitch-chat-rules-saved`, `twitch-disconnected`: never what
    they say), the Stream Deck plugin's button and its Taurilanzi link
    (`used/remote-get-stream-deck`, `remote-get-taurilanzi`), the size
    picked under *App size* (`used/window-size-mini`…), a key set from the Sounds tab's
    hotkeys button and Clean mic's hotkey pressed (`used/hotkey-quick-set`,
    `clean-mic-hotkey`: never which key), the hotkey that opens Onion Board set or
    pressed (`used/open-app-hotkey-set`, `open-app-hotkey`: never which key), playing sounds by their number switched on, with
    another key than Alt, used, or a number no sound has (`used/number-keys`,
    `number-keys-other-hold`, `number-keys-played`, `number-keys-none`: never which
    number), holding a key of your own for it, its list of matching sounds switched on or
    shown, and the digits set to win over your hotkeys (`used/number-keys-custom`,
    `number-list`, `number-list-shown`, `number-digits-first`: never which key), the goose hidden in its card (`number-goose`), the setup guide's *Join the Discord*
    (`used/setup-discord-join`), and feedback or a report that couldn't be sent
    (`used/message-send-failed`; one that was sent is never counted here).
- **Your Twitch channel's name, only if you ask:** once you're connected, the Twitch card
  (Settings → Remote) has a box, *Let the Onion Board developer see this channel's name*,
  off until you tick it. While it's ticked and you're connected, the daily count adds
  `twitch-channel/<login>` (your channel's Twitch login, nothing else about it), so the
  developer can see who streams with Onion Board. Unticking it, *Disconnect* (which also
  unticks it, so another account is asked again) or switching the count off stops it;
  it isn't restored from a backup.

**Problems, as counts only, soon after a start:**

- `crash/<version>`, `error/<version>` or `freeze/<version>` for each crash or freeze
  report saved in `crash-reports\` since the last send, with where it happened in
  Onion Board's own code: the error's type (such as `KeyError`) and the file and line
  (such as `engine/playback/engine.py:1090`, which anyone can look up in the public source),
  the chain of Onion Board's own code that led there (file, line and function, up to 16) and
  the Python library function it was raised or stuck in (such as `threading.wait`). The same
  problem twice in one send is one event with a count. A freeze also says how long it lasted
  (`lasted-under-10s`, `lasted-10-30s`, `lasted-30s-2m`, `lasted-2m-plus` or
  `never-ended`) and whether the window itself was busy, another part of the app was
  (with its line of Onion Board's code), other parts only waited for Python's lock
  meanwhile, or nothing was (`busy-window`, `busy-thread@…`, `busy-waiting`, `idle`),
  with its length in whole seconds when the report says it
  (`lasted_s`), and in plain numbers how much memory Onion Board itself was using
  (`app_mb`, `app_ram_mb` of it in RAM, `app_start_mb` once it had started) and its open
  `handles` and `threads` (`py_threads` of them Python's), and how much memory Windows had
  left for any app (`left_mb`); an error says these last ones too. Also, as yes or nothing:
  whether every part of the app stood still (`all_held`), used no CPU (`no_cpu`) and wasn't
  run by Windows at all meanwhile (`paused`), whether Windows held every program's windows up
  (`windows_held`), whether the PC sleeps in Modern Standby (`modern_standby`) and had just woken
  (`just_woke`); and the names of up to 6 of Windows' or Onion Board's own files the window
  was stuck in (`native`, such as `dxgi.dll`; a file of any other program is only `other`),
  with the name of the Windows call it waited in (`native_call`, such as `NtUserPeekMessage`),
  and how many times the screens changed meanwhile (`screen_changes`, a count, only if they did).
  Each also has its **whole stack** (`trace`, up to 32 frames, the
  outermost and the deepest when it's longer): Onion Board's own frames as above, a
  library's as its module, line and function only (`numpy.core.fromnumeric:42:sum`,
  never its file or folder, which can hold your Windows user name), and a frame from any
  file outside the app's own install as just `<outside>`. Also the thread it happened
  on, as the name the app gave it (`thread: link-dl`, numbers in it as `N`), and up to
  3 errors that led to it (`raise ... from`, or one raised while handling another), each
  as its type, `cause` or `context`, and its own stack the same way
  (`cause1_type`, `cause1_how`, `cause1_trace`). That, the kind and the version are all
  that's read from a report: never the error message, paths, devices or log lines. The
  report itself never leaves your PC unless you post it.
- `warned/<version>/<type>@<soundboard/…py:line>`: an error the app caught and showed
  you as a warning instead of crashing, or that stopped the mic effect's set-up (the
  type and the line, never the message), with its whole stack, thread and the errors
  that led to it, written as for a crash above.
- `log.warning` and `log.error`: a line the app wrote to its own log as a warning or an
  error, as the logger's name and, for Onion Board's own code, the file, line and function,
  plus the error's type, our own lines and the whole stack (as for a crash above) when it
  carried one, and for a system error its number (`errno`, `win_error`: 28 is a full disk; also a call to Windows it refused). The line about hotkeys that don't work adds why, as one word (`unreadable`
  or `windows`), never which keys. The line about Windows not handing the app its hotkeys'
  messages adds why (`why`: `refused`, `rewritten`: another program put its own code in front
  of that Windows call, never which program, or `no-queue`) and Windows' error number
  (`code`). The lines about a sound device that
  won't open add what it's for (`dev`: `send`, `headphones`, `stream`, `copy` or `mic`), why, as
  one word (`why`: `unplugged`, `changed`, `in-use`, `not-allowed`, `format`, `exclusive`,
  `no-service`, `driver`, `listed`, `same-name` or `other`) and the error's number (`code`).
  A `no-service` warning can say when the engine last heard about a mic setup restart
  (`mic_setup`: `recent` within a minute, `earlier` in this run, or `none`).
  If a device plays another way, the line says how (`way`: `bigger-buffer`, `directsound`, `winmm`,
  `alsa`, `exclusive` or `default`; for a mic `own-channels`: with all its channels, not the usual
  two); and for a mic that doesn't open in the format asked for, how many channels it has
  (`channels`: `0`, `1`, `2`, `3-4`, `5-8` or `9-plus`), its sample rate (`rate`: `48000`…, or
  `other`) and the Windows sound system it's in (`api`: `wasapi`, `mme`…); never which device. The lines about a sound device that stopped add which of the app's
  streams it was (`lane`: `main`, `mon`, `mic`, `obs` or `copy`), how it stopped (`why`:
  `stopped`, `silent` or `never`, it never started), whether the PC `slept` or stood still
  (`held`) just before (`after`) and what the app's other sound devices did (`others`:
  `playing`, `silent` too, or `none` open); the one about a slow device job, which job (`work`),
  roughly how long (`took`) and whether the other devices opened meanwhile (`others`: `playing`). Never the device's name. The line about a file that wasn't
  imported, or a sound that didn't load, adds why, as one word from a fixed list (`locked`,
  `no-access`, `cloud`, `gone`, `no-drive`, `damaged`, `no-ffmpeg`…), and its kind (`mp3`, `m4a`…: a known file ending, else `other`), never its
  name or folder. The line about a voice's recordings that couldn't be downloaded (Cat, Farm,
  Drum kit…) adds why, as one of the words a failed download has (`offline`, `timeout`, `tls`…).
  The line about a line of text the computer voice couldn't speak adds what reads it
  (`reader`: `powershell` or `direct` for Windows' voices, `server`, `program` or `custom` for
  one of your own, `language`, `computer` or `clip`), why, as one word (`why`: `no-start`,
  `no-answer`, `stopped`, `voice-error`, `no-voice`, `server-off`, `server-error`, `timeout`,
  `not-installed`…) and the error's number (`code`): never the text, the voice's name or a
  server's address. The line about an error in
  Windows or a library that was caught before it could end the app adds which (`native`:
  `access-violation`…, or Windows' code) and its stack, as for a crash above.
  The line about Clean mic's Strong going back to Normal adds why (`not-installed`,
  `no-start`, `too-slow` or `no-answer`).
  A line about memory running out (`MemoryError`) adds, in MB, how much memory Windows still
  had for any app (`left_mb`) and how much Onion Board itself used (`app_mb`) at that moment.
  Every line also says the thread it was
  written on. A message from Qt (the toolkit that draws the windows) is one word from a fixed
  list for what it was about (`said`: `font-old`, `media-open`, `window-size`, `wrong-thread`,
  `painter`, `painter-nested`, `painter-no-pixmap`,
  `painter-no-image`, `painter-no-device`, `painter-not-begun`, `painter-unbalanced`,
  `clipboard`..., or `other`; the list is `soundboard/core/diagnostics/qtsaid.py`)
  and the file, line and function of Onion Board's own code that was running.
  A sizing warning can also identify the dialog (`window`, from a fixed list of
  classes in the same file, never a title or screen name). Anything else
  that logs (add-ons, libraries) is its logger's name and thread only. Never the line's text. The same place
  again is one event with a count, at most 20 different ones a run. Only `log.error` makes
  a send of its own; `log.warning` waits for the next one.
- `run.start`, `run.ready` (the window, or only the tray icon, is up: `startup_s`, how many
  seconds the start took, and how many of them each part took: `boot_s`, `imports_s`,
  `window_s`, `devices_s`, `update_s`, `sounds_s`, `preload_s`, `shown_s`; `read_s`, how long reading the
  app's own files off the disk took, meanwhile; `update` when
  the start installed a newer version instead of opening) and `run.end` (a clean quit, with how long it ran: `under-15m`,
  `15m-1h`, `1-3h`, `3-8h` or `8h-plus`, and in whole seconds as `lasted_s`), with a random
  ID for this start of the app, so one run's events can be read together. The ID is kept
  on this PC only while the app runs (in `last-run.json`, deleted at a normal quit; after
  a crash it's read once at the next start, so that run's reports count as its own, and
  replaced; which run that was stays in `last-told.txt` until the next normal quit, so it's
  never reported twice). They wait for a send that's going anyway, and closing the app sends `run.end`.
- `timing`: how long a download from a link or a web search took (`what: download`, the
  site's name from the fixed list, `link` or `search`, and `yes` or the fixed reason it
  failed) and how long putting the mic effect on a mic took (`what: mic-setup`, `install`
  or `reinstall`, and `yes` or the fixed reason it failed): how many since the last send
  and the average, longest and shortest in seconds. Also how long a sound device that
  stopped was gone until it played again (`what: device-gone`, with the same fixed words,
  and `at-once` or `later`: whether opening it again failed first). Never the link, title,
  mic or device.
- `failed/<version>/<what>/<detail>`: a download, search, FFmpeg get or check, mic effect
  set-up or add-on install that failed for a reason the count's fixed words don't
  cover, with what was known where it failed: the error's type (yt-dlp's own, for a
  download) and the line of Onion Board's code it came from, for a download where in
  yt-dlp it broke (yt-dlp's own module, function and line, as
  `ytdlp-extractor.youtube._video-_real_extract-4419`: never a value, link or title), the
  site's name from the same fixed list as the download count (`site-youtube`), a web status
  (`http-403`), a Windows error or exit number (`err-5`, `exit-2`; for a mic set-up whose
  admin step Windows couldn't start: `no-start` and that number, `no-start-first` when
  that was only the first of its two tries), or which wait ran
  out (`helper`, `connect`, `read`). A lookup helper timeout distinguishes a search,
  a pasted link (with the site from the fixed list) and a batch of links.
  For an FFmpeg that won't start (`ffmpeg-broken`, or
  `ffmpeg-passed` when another copy on the PC works and is used), whose it is, in one word
  (`own`, `winget`, `scoop`, `choco`, `python`, `script`, `path`), never where it is. For an add-on install step none of its fixed words
  explain, the name of the last error type it printed with its number
  (`OSError-errno-22`), else its exit code or `timed-out`; for one whose file was gone while
  it still needed it, which kind (`file-gone-temp` for the temp folder, `-program`, `-addon`
  or `-other`, never its name or place) and `-low-disk` when the drive had under 500 MB
  free; for the Python an add-on needs,
  why it couldn't be got (`http-403`, `checksum`, `err-10054`). For a voice add-on's helper
  program that stopped by itself (`helper`), which add-on, how far it got (`starting`,
  `loading`, `running`) and its exit code or one word (`memory`, `download`, `no-call`,
  `wont-quit`) or error type. For one of the app's two own
  audio files that didn't load (`audio-dll`), which one (`obdsp`, `obengine`) and
  `missing`, `wrong-version` or the Windows error (`err-5`). For Windows' speech voices
  that didn't start or lost a line (`speech-start`), which of the app's two helpers
  (`powershell`, `direct`), how (`no-answer`, `ended`, `exit-1`, `locked-down`, an error's
  type or number) and at which step (`start`, `classic`, `list`, `new`). For *Describe a
  voice* (`voice-describe`), the service's name from the app's own list and the web status
  or error (`http-503`, `timed-out`, `bad-reply`), for a refused key whether it starts the
  way that service's keys do (`key`) or not (`not-a-key`), `no-credit` when the account
  there is out of credit or at its spending limit, or `key-not-sent` when what was
  typed can't be a key and never left the PC; never the key, its length or your words. For
  a file in the custom voices folder that can't be used (`custom-voice`),
  the error's type, or `no-piper`. For a voice model that wasn't imported (`voice-import`),
  its kind (`rvc`, `beatrice`), a word for why (`memory`, `timeout`, `wont-run`…) and the
  error's type or the converter's exit code, never its name. For a free sound pack that didn't come (`pack`),
  whether it's a pack of links or one file, a word for why (as for a failed download) and
  the web status or error number, never which sounds. For a radio station that
  wouldn't play (`radio-station`) or the station list not loading (`radio-list`): a web
  status or one word for why (`no-answer`, `stopped`, `tls`, `dns`), what the station's
  server answered when asked once more (`server` with `http-404`…), or that the station's
  name led to this PC or the home network and to what sort of address (`name` with
  `offline`, `nowhere`, `this-pc`, `lan`, `shared`…), never which station or address. For
  Windows' own open, save or folder window that got stuck (`file-window`), how
  (`not-shown`, `silent`, `closing`, with `-back` when it answered again), and the Windows
  function and the program file it was stuck in (`NtWaitForSingleObject`, `shell32.dll`),
  and whether it was Windows' own or another program's in its place (`windows-own`,
  `replaced`, never which program), never the folder or the files in it. For a MIDI device a hotkey uses that Windows won't
  open (`midi-open`), Windows' reason as one word (`error`, `bad-device`, `not-enabled`,
  `invalid-handle`, `no-driver`, `no-memory`, `not-supported`, `bad-number`, `invalid-flag`,
  `invalid-param`, `not-ready`, `other`, or `no-helper`: the MIDI helper didn't start), never
  the device's name (`feature/midi-helper` counts that the helper opened one).
  `midi-open-recovered` counts a successful retry once per run, without the device name.
  Never the message, a link, a path or a title.
- `unclean-exit/<version>/<why>` when the last run ended without the app closing
  itself: `native-crash`, `windows-error`, `not-responding`, `while-closing`, `frozen`,
  `pc-restarted` or `ended`; for a crash also the error's name (such as
  `access-violation`) and the Windows file or the line of Onion Board's code it
  happened in (such as `Qt6Core.dll`), how far into that file (`offset`, such as
  `0x157469`: which of its functions it was), and whether the app was closing then. For a
  native crash also three plain numbers about Onion Board's look at Discord's voice
  settings: how many of Discord's data files it had read, how many it couldn't make sense
  of and the size of the biggest (`discord_tables`, `discord_bad`, `discord_kb`), never
  what's in them; the whole stack of the part that crashed (`trace`, written as for a crash
  above); how many files of other programs, such as an overlay, were loaded inside
  Onion Board (`other_dlls`); and four numbers that tell a fault of the PC from one of the app:
  how many times other programs crashed on it in the last two weeks and how many different
  ones (`pc_crashes`, `pc_crashed_apps`), how many blue screens it had (`pc_blue_screens`) and
  how many errors Windows logged from the processor or the memory (`pc_hw_errors`), 200 at
  most of each. Only ever the numbers, never which programs. When Qt
  itself ended the app, also Qt's own words with every name, path and number taken out
  (such as `qthread-destroyed-while-thread-is-still-running`), the kind of thread
  (`MainThread`, or `Dummy-N` for one Qt started) and the line of Onion Board's code
  running then; when Windows wouldn't give it memory to draw a window in, also how big
  that window was, to the nearest 100 pixels (`buffer_w`, `buffer_h`). About the screens,
  only counts, seconds and yes/no: whether the app's guard for Windows having no monitor
  was on, how many times it held the screens through one, how many monitors Windows
  listed and how many seconds since Windows last said the displays changed (never a
  monitor's name, size or ID). About memory, three plain numbers
  in MB: how much Windows still had for the app when it last checked in, the least it had
  while the app ran (`left_mb`, `left_low_mb`) and how much Onion Board itself used
  (`app_mb`). Beside them, how many drawing and window objects Onion Board had open
  (`gdi_objects`, `user_objects`: Windows allows a program 10,000 of each). When Windows closed it as Not
  Responding, also what Windows says it hung on, as one of a few fixed words (`hang_type`,
  such as `cross-thread`), and how many seconds the app had been silent by then
  (`silent_s`).
  When its window was frozen, how many seconds it had been when the app last checked in
  (`stuck_s`), and whether the PC was started or signed in to again since (`pc_restarted`).
  For that and for Not Responding, also the lines of Onion Board's own code that led to
  where it was stuck (file, line and function, 16 at most, `stack`).
  When it was closing, how that went, in seconds: how long it had been
  closing (`closing_s`, `closing_ran_s`), which step of closing it was on, as Onion
  Board's own name for it (such as `Config.save`), and how long that and each slow step
  before it took (`closing_step`, `closing_step_s`, `closing_slow`), whether Task
  Manager asked it to close (`closed_by`, even if the process ended before the first
  closing step), and whether the PC was started or signed in to
  again since (`pc_restarted`).
  For `ended` (no crash was found), only what is known about it: whether
  Windows logs crashes on this PC (`crash_log`: `on`, `off` or `unread`), whether the app's
  own note of the run was lost (`box`: `missing`, `blank`, `damaged`, `unreadable`, or `old`
  when an earlier run's was still there),
  whether the app ended by itself without a quit (`exited`), whether it had been opened into
  the tray, by Windows after it ended, or as usual (`opened`: `tray`, `restarted`, `window`),
  what kind of program opened it and then opened it again (`opened_by`, `again_by`:
  `explorer`, `task`, `task-manager`, `script`, `setup`, `itself`, `gone` or `other`, never
  the program's name), and how many seconds after signing in to Windows it was opened
  (`signed_in_s`), and opened again after it was last seen (`again_s`). The app works this
  out on your PC, from its own notes, Windows' Application log and whether Windows' error
  reporting service is switched off.
- `startup-failed/<version>/<why>`, once, for a run that died before it got that far
  (a crash while a module or Qt loaded), with the same kind of detail when it's there
  (the native stacks faulthandler caught, or Windows' own error for that run's process),
  else the name of a Python error and the line of Onion Board's code it happened in
  (such as `AttributeError@soundboard/core/app.py:650`), else how far the start got
  (`stage-boot`, `stage-setup`, `stage-qt`, `stage-restart-wait`, `stage-loading`,
  `stage-window`, `stage-ready`), or `no-trace` when there's nothing at all. When one of the
  app's own files didn't load: whether it was `gone`, `held`, `refused` or `there` (`file`:
  never its name or folder). With no error found: whether Windows logs crashes on this PC
  (`crash_log`) and how many seconds later the app was opened again (`again_s`).
- More than 10 problems in one send are cut to 10 plus one `problems-dropped/<bucket>`
  (`1-10`, `11-50`, `51-plus`).

**Send feedback** ("What would you improve?") also counts your picks, with a
one-off random session instead of this PC's ID, so they can't be linked to you or to the
daily count: `improve/sounds`, `improve/looks`… (only the names in `IMPROVE` in
`soundboard/core/reports/usage.py`), the follow-up ticks that open under a pick
(`improve/sounds/memes`, only the names in `IMPROVE_MORE`). What you type goes only in
the message itself (the table above), never in the count. Versions up to 2.15.1 sent it with
the picks as dashed words, at most 200 characters.

**Enjoying Onion Board?** (a card asked at a start once you really used the app: 60 sounds
played or features used in all, counted only while the count is on; then at most twice
more, each after 300 more and 3 weeks, and never again once you typed something) sends your thumb the same way, with a one-off random session: a
`feedback` event with `positive` or `negative`, what you typed under it (at most 100
characters; anything that looks like an email address, a link or a long number is taken out
first), and `shown` / `dismissed` when it's shown or closed
without a thumb. After a thumb down, the uninstall card it offers sends the same way
`uninstall-shown` when it's shown and `uninstall-yes`, `uninstall-keep` or
`uninstall-dismissed` for how it was closed. How many things you did each day stays on
your PC.

**Switching it off** (the installer's box, or Settings) sends one last
`opt-out/installer` or `opt-out/settings` with no ID, tag or session, so it can't be
tied to anything sent before (only when it was on until then, never in Offline or Tor
mode, and the installer waits at most 5 s); after that nothing is sent.
**Uninstalling** sends one `uninstall/<version>` (the uninstaller runs
`OnionBoard.exe --uninstall-count`; not in Tor mode, and it gives up after 15 s).

**Nothing else:** no user name (except the Twitch channel above, if you tick its box), PC name, sounds, settings, devices, games or crash
messages, and the app doesn't send its IP address in the message (the server sees the
connection's address like any site, and doesn't keep it).

### Switches and Offline mode

Settings → Privacy & security has a switch for each feature in the *Switch* column
above, grouped into Sounds and radio, Voices, Updates and add-ons, and Setup downloads,
and *Offline mode*, which switches them all off. The installer's *Your privacy* page
has the same *Offline mode* box (or `/OFFLINE=1` for a silent install): it's written to
`config.json` before the app first starts, so the app never goes online at all, and
it unticks the installer's own downloads (VB-Cable, live voice, Tor) and skips FFmpeg.
Connection settings live on Settings → Connection; automatic update preferences
live only on Settings → Updates. Changing a category does not change permissions.
Off means fully off, in every
Connection mode: every request names its feature, and `soundboard/online/network/net.py` refuses a
switched-off one (or one that names none) before anything is looked up or connected.
FFmpeg and Qt connect from C++, so they always go through the app's loopback relay,
Direct mode included; the relay's per-launch login names the feature, and the relay
refuses a switched-off one. Programs the app starts get their own feature's login
(`pip`: add-ons; the live-voice helper: voices, plus `HF_HUB_OFFLINE=1` while that's
off, so it only uses a speech model it already has). Sounds from the web also have a
switch per site (YouTube, SoundCloud, Myinstants, other links). Everything is on by
default, except what was already opt-in (play counts).

A change applies to what's already running, not only to what starts next: switching
a feature off, turning on *Offline mode* or changing the Connection setting cuts that
feature's open connections, so a download in progress (an update, a model, a sound)
stops instead of finishing the old way, and a playing radio station stops (or, after
a Connection change, reconnects the new way). The update download also checks its
switch between chunks.

Not covered: links you open in your own browser (GitHub issues,
Report on GitHub, release pages), the installer's own downloads (FFmpeg, VB-Cable, live voice), and
Windows Update installing a voice or the PowerShell VB-Cable download (they can't go
through the app's connection, so their buttons are disabled while their switch is off).
A custom voice that's a program you added may go online on its own; it gets the
voice servers' login, but one that ignores proxy settings can't be stopped.

### Through a proxy

Settings → Connection → *Through a proxy* sends what the app
fetches through a SOCKS5 (`socks5h://host:port`; `socks5://` and a bare `host:port`
mean the same) or HTTP (`http://host:port`, via `CONNECT`) proxy. All of it goes
through `soundboard/online/network/net.py`:

| What | How it reaches the proxy |
|---|---|
| Update checks and downloads, the yt-dlp updater, Myinstants, translation models, Onion Watch, AI voices, Onion Pocket, Tor's download, custom voice servers, the usage count, a sound's or an autoplay's picture from a link | `net.urlopen()`: connections are opened by the proxy, and site names are sent to it unresolved |
| yt-dlp (searches, link look-ups, downloads, and the ffmpeg it may start) | its `proxy` option, set to the relay |
| Radio Browser and search thumbnails (Qt's network managers; a thumbnail goes under the switch of the site its server belongs to) | an HTTP proxy setting pointing at the relay |
| Radio streams (Qt Multimedia / FFmpeg), including redirects, HLS playlists and segments, and ICY titles | the `http_proxy` environment variable, pointing at the relay |
| Programs the app starts while the proxy is on (`pip` installing a module, the AI voices helper's model download, the live-voice helper's Hugging Face download / check) | `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`, pointing at the relay. A helper already running keeps the setting it started with |

The relay is a small HTTP proxy inside the app that listens on `127.0.0.1` only,
needs a random per-launch secret (Basic auth, compared with
`secrets.compare_digest`) and makes every onward connection through the proxy. It
refuses targets on this PC or the home network (loopback, private and link-local
addresses, `.local`, `.lan`).

In Direct mode the relay still carries FFmpeg's and Qt's connections (that's where
their switches are enforced). There, names are looked up on this PC anyway, so the
relay looks a name up first and refuses one that leads to this PC or the home network:
a radio station (or a stream redirect) whose name resolves to `127.0.0.1` or a router
address isn't played. Two kinds of answer only look like that and are allowed: a VPN
app's stand-in addresses (`198.18.0.0/15`, which only the app itself answers), and the
addresses an IPv6-only connection makes for an IPv4 site (`64:ff9b::/96`), judged by the
IPv4 address inside. FFmpeg's environment has no `no_proxy` list, so a redirect to
`127.0.0.1` or `localhost` goes through the relay too instead of straight to this PC,
and the relay refuses it in every mode: every station comes from Radio Browser, so
nothing the radio plays lives on this PC. (For the other features, Direct mode keeps
this PC reachable through the relay, as it was before the relay ran there.)

- **Fails closed.** If the proxy is unreachable, refuses, or its address can't be
  used, the request fails with a message saying so. Nothing falls back to a
  direct connection. A mode this version doesn't know (from a newer version's
  `config.json`) counts as a proxy with no address: nothing goes online.
- **DNS** goes through the proxy. While it's on, the radio player no longer looks a
  station's name up on this PC to check it isn't on the home network (that would
  tell your DNS server which station it is); the relay refuses home-network
  addresses instead.
- **Stays direct:** `127.0.0.1`, `::1` and `localhost` (a custom voice server on
  this PC, module links, the remote-control API). A custom voice server elsewhere
  on your network goes through the proxy like anything else. Radio streams are the
  exception: nothing a station sends the player to on this PC is reached.
- **Switching** applies at once: Qt's network managers are switched and their kept
  connections dropped, open relayed connections are closed, and a playing radio
  station reconnects.
- **Not covered**, because the app doesn't make these requests itself: pages it
  opens in your web browser (*Open a GitHub issue*, *Report on GitHub*, a release page), the
  installer's downloads (VB-Cable, `winget`), Windows Update (*Install the … voice*)
  and the VB-Cable installer the setup guide starts (Windows PowerShell uses
  Windows' own proxy setting, not this one). The config keeps the proxy address
  (with any password in it) in `config.json`. It's never exported with a backup
  or written to the log.

### Through Tor

Settings → Connection → *Tor* sends everything above
through the app's own Tor instead of a proxy: the same paths and rules (fails
closed, DNS through Tor, loopback stays direct), with Tor's SOCKS port on
`127.0.0.1` as the proxy. Off by default. The app doesn't ship Tor: it's only
on your PC once you press *Get Tor* or tick *Private connection (Tor)* in the
installer (see *Get Tor* in the table above); a source checkout can also use
`tools/buildtools/fetch_tor.py`. Uninstalling leaves it in `%APPDATA%\OnionBoard\tor\bin\`
with your settings; delete that folder to remove it.

| When | Where | Why |
|---|---|---|
| Tor mode is on and the app first needs the network (or you pick *Tor* in Settings) | the Tor network: Tor's directory authorities and relays (or, with *Hide that I'm using Tor*, the Snowflake broker via a CDN plus WebRTC volunteers, or the built-in obfs4 bridges) | `tor.exe` connects ("bootstraps"). Its data folder is `%APPDATA%\OnionBoard\tor\` (directory cache, the control-port cookie); it logs at notice level with `SafeLogging` (no addresses) to the app only |

- **What it is.** `tor.exe` and `lyrebird.exe` are the Tor Project's own Windows
  Expert Bundle (`dist.torproject.org`), unmodified. The download is checked
  against a SHA-256 pinned in `soundboard/online/tools/torget.py`, taken from the
  release's GPG-signed `sha256sums-signed-build.txt`. Antivirus programs sometimes
  flag `tor.exe` (a false positive common to Tor).
- **Only while it's needed.** Tor starts when Tor mode is on and something goes
  online, and stops when you switch Tor mode off or the app quits. It's tied to
  the app three ways (a Windows job object that kills it with the app, even after a
  crash; `TAKEOWNERSHIP` on its control connection; `__OwningControllerProcess`).
  Its SOCKS and control ports are on `127.0.0.1`, picked by Tor, and the control
  port needs the cookie only the app can read.
- **The switches still hold.** A feature that's switched off is refused before
  Tor is asked, so it never starts Tor; in Offline mode `tor.exe` isn't started at
  all, and one that's running stops. *Try this one without Tor* only skips the
  Connection setting: that site's switch still has to be on.
- **Waits, then fails.** Until Tor has connected, a request waits (the app shows
  how far Tor has got) and then fails if Tor doesn't make it. It never goes direct.
- **YouTube** often turns Tor away ("Sign in to confirm you're not a bot", HTTP
  429 / 403). The app then asks Tor for a new identity (`SIGNAL NEWNYM`: new
  circuits, usually another exit) and tries again, up to 3 times. If YouTube still
  refuses, it says so and offers *Try this one without Tor* (search: *Search this
  without Tor*). Only that click makes that one request directly, and the site then
  sees your own address.
- **Radio** streams reconnect over a new circuit if theirs breaks (more retries
  and more time than without Tor).
- **New identity** (Settings) sends `NEWNYM`: new connections leave from a
  different exit. Connections already open (a playing station) keep theirs.
- **What Tor hides:** your IP address from every site the app contacts (YouTube,
  SoundCloud, Myinstants, Radio Browser, radio stations, GitHub, PyPI), and which
  sites those are from your internet provider. With *Hide that I'm using Tor* the
  provider also can't easily tell that it's Tor at all.
- **What it can't hide:** what you send. YouTube still sees a Tor exit asking
  for that video; Radio Browser still gets your searches (and your plays, if you
  tick that box); a custom voice server still gets the text. The exit relay can
  see a plain `http://` radio stream (the app prefers `https` where the directory
  lists one). Everything under *Not covered* above stays outside Tor too.
  Connecting looks like Tor to your provider unless *Hide that I'm using Tor* is
  ticked.

No telemetry, analytics or crash upload beyond the anonymous usage count above (crash counts, never crash reports)
(*Count me in*). Its random ID does link your counts together over time, only to fix errors and see which features need work; untick *Count me in* and one last anonymous `opt-out` count goes, then nothing. The update check only reads the public
release list; a new version is installed by itself only while *Install updates by themselves* is ticked (on by
default: untick it in Settings → Updates and nothing is installed unless you click *Update now*). *Export* only writes a zip where you save it; nothing is uploaded. Logs and
settings stay in
`%APPDATA%\OnionBoard\`.

## What *Straight into my mic* changes on your PC

Sounds reach Discord and games through your own mic by default: a small Windows audio
effect (`engine/native/directmic/obmic.cpp`, built from source with the app; `engine/mic/directmic.py`)
mixes them into the mic. It's the one part of the app that needs admin, and it never
goes online.

- **Setting it up** (one click in the setup guide or on the Setup tab, then Windows'
  admin prompt; a one-click repair the same way if Windows takes it off): the app runs its own exe again as admin with
  `--direct-mic install <mic id>`. The id must be a recording device Windows lists,
  and the DLL copied is always the one inside the app, never a path from the command
  line. That step copies it to `%ProgramFiles%\Onion Board Mic\` (which only admins
  can change; the file is named after its SHA-256), registers it as an audio effect under
  `HKLM\SOFTWARE\Classes` (`CLSID\{C55E76FE-…}` and
  `AudioEngine\AudioProcessingObjects`), and puts it in that one mic's stream-effect
  slot (`MMDevices\Audio\Capture\<mic>\FxProperties`). An effect the mic's driver
  had there is kept and run first, inside ours. Every value is noted under
  `HKLM\SOFTWARE\OnionBoard\MicPlugin` before it changes. Windows' audio stops for a
  few seconds while this happens; a helper started first brings it back however the
  admin step ends, along with the services that run on it (Windows' MIDI service...).
  One admin step runs at a time, every command it runs has a time limit, and a set-up
  that fails half-way puts the mic back as it was. It logs to
  `%ProgramData%\OnionBoard\directmic-admin.log`.
- **The mic helper** (so Windows asks once, not on every repair or change of mic): the
  first set-up also copies `obmichelper.exe` (only the admin step above, with its own
  copy of the effect DLL) to `%ProgramFiles%\Onion Board Mic Helper\` (admins only) and
  registers a scheduled task, `\Onion Board\Mic helper`, that runs it as SYSTEM. It has
  no trigger and isn't a service: it runs only when Onion Board starts it, for the few
  seconds a job takes. The task's permissions let only the Windows accounts that set it
  up (and admins) start it: each user account (local, domain or work / school) that
  went through Windows' prompt for it, listed in `users.txt` in its folder. A standard
  user who typed an admin's password there counts as the one who asked: the app passes
  its account (`--for`), and the admin step accepts only a real user account with a
  profile on this PC. Another account setting it up never takes it away from the first.
  After registering, the task is read back from Task Scheduler and deleted again unless
  it really runs as SYSTEM, has no trigger, runs our program and has exactly those
  permissions. The app asks for a job with a one-line file in
  `%ProgramData%\OnionBoard\MicHelper\requests\` (those accounts may add files there
  and change only their own, nothing else) and reads the answer from `...\results\`
  (admins only, so nothing can steer what SYSTEM writes). The helper opens each request
  without following links, checks on that open handle that it is a small plain file
  with one name, and reads it from the same handle. While it works on a job it keeps a
  heartbeat file in `results\`: the app waits as long as that is fresh (a second admin
  copy now would fail), and falls back to Windows' prompt soon after it stops (a helper
  killed half-way). A request is only ever matched against a fixed list
  (`install`, `reinstall`, `cleanup` or `uninstall` with a mic id, `uninstall`,
  `remove-all`), never used as a path or shown, and anything else is refused. The
  helper installs only the DLL inside its own Program Files folder, so it can't be
  used to put any other code into Windows' audio: a new version of the effect still
  needs Windows' prompt, which also updates the helper. It logs what it does to
  `%ProgramData%\OnionBoard\michelper.log` (made at its first request; kept to about
  1 MB, with one older copy, as is `directmic-admin.log`, where the steps run after
  Windows' prompt go). `obmichelper.exe` isn't code-signed; each release's
  VirusTotal scan covers it.
- **The data folders**: anyone signed in can make folders in `%ProgramData%`, so before
  writing anything there the admin step makes `%ProgramData%\OnionBoard` a real folder
  owned by Administrators that only admins can change (a link someone put there is
  removed, never followed; so is anything inside not made by an admin), and sets
  `MicPlugin`'s own access on the folder itself, without walking what's inside.
- **The shared file**: `%ProgramData%\OnionBoard\MicPlugin\` lets LOCAL SERVICE (the
  audio engine), WRITE RESTRICTED and signed-in users make and change files in it, but
  not delete, rename or swap the folder itself, nor make folders in it (admins and SYSTEM
  have full access; store apps none). The board writes what others hear there, and the effect writes the
  clean mic back, so the board's meter and voice changer hear only you. Every app
  recording that mic runs its own copy of the effect. When the board is closed or
  late, the effect crossfades back to the plain mic. Since others can write the file,
  the effect trusts nothing in it: a damaged, cut-short or tampered file (even one
  that makes reading it fault) gets the plain mic passed through, never a crash of
  Windows' audio engine. `tools/directmic/fuzz_directmic.py` tests this.
- **Taking it off**: uninstalling Onion Board runs `--direct-mic remove`, which (through
  the mic helper, or else after Windows' prompt, and only if the effect or the helper
  is there at all) does what `--direct-mic uninstall` (as admin) does: put every mic's
  values back from the notes, unregister the effect and delete `Onion Board Mic` and the
  notes. Then the helper's task is deleted and its files and `MicHelper` folder
  removed (files in use at that moment, at the next restart); any piece of it counts,
  a task without its folder or a half-done update's folder too. The helper is for the
  whole PC: on a PC with several accounts, one of them uninstalling takes it away for
  all (the next set-up asks Windows again). What can't be cleaned up: a helper left by
  deleting the app's folder by hand (no uninstaller runs), or by uninstalling a version
  older than the helper after going back to it. That task never runs on its own; the
  next Onion Board install's first set-up replaces it and its uninstall removes it, or
  delete the task `\Onion Board\Mic helper` and `%ProgramFiles%\Onion Board Mic Helper`
  by hand. Taking the effect off a mic in Setup keeps the helper, so putting it back
  needs no prompt. If Windows already took the effect off (a
  driver update, *Reset sound settings*), what's there now stays. The shared file and
  the admin log stay in `%ProgramData%\OnionBoard\`, unless you say Yes to the
  uninstaller's *Also delete your sounds and settings?*: then, once the effect and the
  helper are off, that folder goes too (`soundboard/core/upkeep/uninstallclean.py`, in the
  same admin step that removes Onion Pocket's firewall rule, which every uninstall
  does on a PC that has one).
- **The virtual cable**, the fallback, is VB-Audio's own signed driver: installed by
  `tools/packaging/installer/install-vbcable.ps1` only when you ask, and removed by VB-Audio's own
  uninstaller (Setup tab → *Remove the virtual cable*, or the uninstaller's question),
  both after Windows' admin prompt.

## What the app reads and writes in Discord's settings

Discord's own noise suppression, echo cancellation and automatic gain wipe sounds out,
so the app checks them and, when you press the setup guide's Discord button, switches
them off (`soundboard/features/setup/discordcfg.py` reads, `soundboard/features/setup/discordtalk.py` writes).
None of it ever goes online, and nothing from those files is written to the log.

- **Where:** Discord keeps its settings in its web storage, a LevelDB folder at
  `%APPDATA%\discord\Local Storage\leveldb` (and the same for Discord PTB, Canary and
  Development). The same folder also holds Discord's login.
- **Reading:** the app scans those files for one entry, `MediaEngineStore` (Discord's
  voice settings, as JSON), and keeps only the voice switches it needs from it. Nothing
  else in the folder is parsed, kept or shown, the login included.
- **Writing:** only after you press the Discord button and say Yes to Discord being
  closed (it ends a call): the app closes Discord, adds one new `MediaEngineStore`
  record to the end of the folder's log file, reads it back, and undoes it if anything
  is off. How you had it is saved in `%APPDATA%\OnionBoard\config.json` (the voice
  switches only), and put back when Onion Board closes (unless you untick *Turn Discord mode off
  when I close Onion Board* on the Setup tab), by Settings → Audio → *Sound driver* → *Put
  Discord back*, and by the uninstaller.
- **Copies:** before each write, the voice settings it replaces (the `MediaEngineStore`
  JSON, nothing else) are saved to `%APPDATA%\OnionBoard\discord-backup\<client>\<time>.json`,
  so they can be put back by hand. Discord's own files are never copied, and the app
  never reads, copies or keeps Discord's login token. At most 3 per client are kept,
  none older than 14 days, and only on this PC. Delete the `discord-backup` folder to
  remove them; the uninstaller's *Also delete your sounds and settings?* removes them
  with the rest. Older versions copied Discord's log file there instead (which could
  hold the login): the app deletes those copies a few seconds after it starts.

## Anti-cheat

Onion Board never touches a game's process: it doesn't inject code into it, read
or write its memory, hook it, or install a kernel driver of its own. What it does
use is plain Windows APIs that any desktop app can call:

| Feature | What it does | Touches the game? |
| --- | --- | --- |
| *Straight into my mic* | an audio effect DLL that Windows loads into its own audio engine (`audiodg.exe`), not into the game ([details](#what-straight-into-my-mic-changes-on-your-pc)). It isn't code-signed | no |
| Hotkeys | `RegisterHotKey`: Windows tells the app when one of its own key combos is pressed. No keyboard or mouse hook. With *Games get the key too* (Settings → Keys in games, on by default) the app also gets a copy of every key press through Windows' Raw Input (`RIDEV_INPUTSINK`), to spot its own combos without taking them from the game; key presses are never logged, stored or sent, only matched against your hotkeys. Untick it and only `RegisterHotKey` is used. A hotkey another program already took, or plain F12 (Windows keeps it for debuggers), is watched instead: 50 times a second the app asks Windows whether that one key is down (`GetAsyncKeyState`) | no |
| Auto push-to-talk | `SendInput` holds the push-to-talk key you set, only while a sound is going out | sends that one key, like a keyboard would |
| MIDI pads | reads the controller through Windows' MIDI API (in a helper process of the app's own once Windows' MIDI service has restarted) | no |
| Overlay | a separate always-on-top window that never takes focus, drawn by the app itself | no (drawn on top, not inside) |
| Onion Watch screen triggers (add-on) | copies the game window's picture (`PrintWindow`, or the screen through `BitBlt` / DXGI desktop duplication) and compares it with your pictures. It plays sounds; it never presses keys itself | reads pixels only |
| App audio / game detection | Windows' per-app audio capture, and `OpenProcess` with `PROCESS_QUERY_LIMITED_INFORMATION` (the least access there is, as Task Manager uses) just to read a program's name and whether it's still running. A refused handle is treated as "running" | a name-only handle, closed at once |

None of the anti-cheats checked (Riot Vanguard, Easy Anti-Cheat, BattlEye, FACEIT)
publish a rule against any of this: their published rules target vulnerable or blocked
kernel drivers, code loaded into the game, and cheats or macros that play the game
for you. The app has been used in real Valorant (Vanguard) and Fortnite (Easy
Anti-Cheat) parties without a complaint (Vanguard ignores the injected push-to-talk key,
so hold it yourself there), but no one can promise what an anti-cheat will do next, so
if one ever complains, please
[open an issue](https://github.com/Onion-Alien/onion-board/issues).
Two sensible habits: set your push-to-talk key to the game's push-to-talk only (never
a key that moves or shoots), and don't build Onion Watch triggers that react to
gameplay in a way that helps you play.

## For users filing bug reports

`%APPDATA%\OnionBoard\onionboard.log` contains file paths that include your
Windows user name. Skim it and replace anything personal before attaching it to a
public issue. It can also name a site a download or radio station failed on.
*Keep an app log* (Settings → Connection) switches it off and deletes it. Crash reports (Settings → About's *See report*, and
`%APPDATA%\OnionBoard\crash-reports\`) already have your home folder, user name
and computer name replaced — still skim them before posting.
