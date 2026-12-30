# Help

Back to the [README](../README.md). Not here? Ask in the [Discord](https://discord.gg/FhKGaWCWHM) or [report a problem](https://github.com/Onion-Alien/onion-board/issues/new/choose).

## My friends hear nothing

- Your mic's status (the side menu, and the *Setup* tab) should say **Connected**, not a warning.
  Straight into your mic, it reads *In your mic: Discord / games hear your sounds*, and Discord or
  the game must use that same mic.
  With the cable, their microphone must be `CABLE Output`.
- They hear sounds but not you? Tick **Others hear it** under *My mic*.
- *Hear mic output* at the bottom plays your mic the way others get it.
- Still stuck? Ask in the [Discord](https://discord.gg/FhKGaWCWHM), or [open an issue](https://github.com/Onion-Alien/onion-board/issues/new/choose)
  and attach `%APPDATA%\OnionBoard\onionboard.log` (skim it first: it has your device names).

## Discord settings

In *User Settings → Voice & Video*, set *Input Profile* to **Custom**, *Noise Suppression*
to **None** and turn *Echo Cancellation* off. Onion Board reads these and warns you if one is in the way.
For less background noise, keep **Clean mic** on (*Settings → Audio*, on by default): it cleans your voice before
your sounds are added, so they aren't touched.

## Why does Windows or my browser warn me?

The app isn't code-signed yet (a certificate costs hundreds a year), so Windows doesn't know it.
Edge / Chrome: **⋯ → Keep**. Blue *"Windows protected your PC"* box: **More info → Run anyway**.
Every release is scanned on VirusTotal (the link is in the [README](../README.md#license)).

## Install with winget

```
winget install OnionAlien.OnionBoard
```

Update later with `winget upgrade OnionAlien.OnionBoard` (new versions reach winget a day or two after
the release).

<a id="on-linux"></a>

## On Linux (beta)

1. Download [`OnionBoard-x86_64.AppImage`](https://github.com/Onion-Alien/onion-board-linux/releases/latest/download/OnionBoard-x86_64.AppImage). It needs a 64-bit PC
   with Ubuntu 22.04 or another distribution that new. On ARM64, take
   [`OnionBoard-aarch64.AppImage`](https://github.com/Onion-Alien/onion-board-linux/releases/latest/download/OnionBoard-aarch64.AppImage) (Ubuntu 24.04 / Debian 13 or newer).
2. Make it runnable: `chmod +x OnionBoard-x86_64.AppImage`, or allow executing it in its *Properties*.
3. Double-click it. Bun sets up a mic called `Onion Board Mic` that Discord and your games can use.

It's a beta, so expect some rough edges. Screen triggers (Onion Watch) are Windows only for now.
Its code and all versions are in [onion-board-linux](https://github.com/Onion-Alien/onion-board-linux). Something broken?
Tell us in the [Discord](https://discord.gg/FhKGaWCWHM).

## Other ways to send your sounds (virtual cable, Voicemeeter, OBS, nobody)

Pick it in Bun's step 2, or later under *Setup → Your mic → How your sounds get in*:

- **A virtual cable**, the backup if your mic won't take it: installs the free VB-Cable. In Discord or
  your game, set your microphone to `CABLE Output` (and Discord's *Input Profile* to **Studio**).
- **Any other device** by name: Voicemeeter, a mixer, a capture card or a second sound card. Nothing is
  installed. In OBS add it as an *Audio Output Capture*.
- **Nobody**: only you hear your sounds. Nothing to change in Discord or your game.

Streamers: *Setup → Speakers and headphones → Also play on → Add a device* sends a copy to more than one place.

## What needs admin, and why?

Only the one-click *straight into my mic* step. It adds a small audio effect to your mic in Windows'
audio engine, backs up that mic's settings first, and puts them back when you switch it off or
uninstall. Windows asks once; a small helper then does repairs and changes of mic without asking again.
The details are in [SECURITY.md](../SECURITY.md#what-straight-into-my-mic-changes-on-your-pc).

## What goes online?

Only what you ask for (searches, downloads, the radio), an update check, and an anonymous daily count
you can switch off. With that count on, it also sends one log if your mic's set-up fails, with your
user name and PC name taken out. Every request is listed in [SECURITY.md](../SECURITY.md#what-the-app-does-on-the-network),
and the app shows each one live under *Settings → Connection → Network activity*.

## How does Onion Pocket (the phone remote) stay safe?

It's off until you switch it on (the *Pocket* tab → *Get Onion Pocket*), only phones on your own Wi-Fi
can reach it (or, if you also switch on *On mobile data*, which needs the app Tailscale, on your own Tailscale network), each with its own key from the QR code, and *Forget phones* locks them all out again.
A phone can play pads, run the radio and the voice changer, mute you and switch your mic on or off,
but it can never hear your mic or read your files. Nothing to install on the phone: it opens in its browser.

## How do I get rid of it?

Uninstall it like any app. Your mic goes back the way it was; your own sounds stay in
`%APPDATA%\OnionBoard\` until you delete them. If the uninstall didn't finish, run
[OnionBoardCleanup.exe](https://github.com/Onion-Alien/onion-board/releases/download/cleanup-tool/OnionBoardCleanup.exe):
it lists what's left and takes it all off when you say so.

## What the download numbers count

The badge in the README counts downloads of the installer from GitHub, refreshed daily. It does not count unique users or completed installs, and in-app updates are left out. The optional anonymous usage count is separate.

## Copyright and takedowns

If a sound in the Community tab (or anything else here) is yours and shouldn't
be, email **onionboard.contact@proton.me** with the sound's name and why, and it comes down. Anyone
can also pick *Report this sound* on a sound in the Community tab.

<a id="chip-in"></a>

## Chip in (crypto only for now)

Trust only the addresses on `github.com/Onion-Alien/onion-board`.

| Coin | Address |
|---|---|
| **Bitcoin** (BTC) | `bc1qrr382vd6xsfavyuqvwxjy5watfd4fqr0tufyk7` |
| **Ethereum** (ETH, USDC…), also Base, Arbitrum, Polygon, Optimism | `0x11C66De40F99628aA52234Ae3aCa550Da5491A32` |
