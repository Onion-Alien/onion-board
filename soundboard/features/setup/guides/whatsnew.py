"""What's new: shown once after an update (or the first start of a newer version over
an older one's settings), before anything else, with what the release added and a
button straight to the settings it's about. Config.whats_new_seen is the newest
version they've seen it for; a first start has nothing to catch up on (library.Config)."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton

from soundboard import __version__
from soundboard.ui.kit.appearance import theme
from soundboard.core.community import feedback
from soundboard.core.upkeep import updates
from soundboard.ui.kit.layout import fit
from soundboard.i18n import _
from soundboard.features.setup.wizard.wizardkit import SMALL_W, aligned, framed


@dataclass(frozen=True)
class Note:
    version: str                       # the release it came in
    headline: str
    items: tuple[tuple[str, str, str], ...]   # (icon, title, one or two sentences)
    page: str = ""                     # the Settings page its button opens ("" = none)
    page_label: str = ""


MAX_ITEMS = 6   # an update over several versions: the newest notes, this many rows at most


def recent() -> tuple[Note, ...]:
    """The notes from 2.0 on, newest first, in the language that's on now. Add one per
    release (tests/core/test_whats_new.py checks this version has one): what a player
    notices, in their words, never the fixes only a log would show."""
    return (
        Note("2.19.0", _("Autoplay shows what's next, and fewer freezes"), (
            ("play", _("See what plays next"),
             _("While Autoplay runs, the next sound's name is in the player bar. Click it to see "
               "the next 8 and change their order.")),
            ("wave", _("Fade between songs"),
             _("Choose it in Settings → General: one song fades out while the next one fades "
               "in.")),
            ("star_filled", _("Open the app with a hotkey"),
             _("Set it in Settings → Hotkeys. Onion Board comes to the front, even from the "
               "tray.")),
            ("sounds", _("Play by number"),
             _("It can list the sounds that match while you type, and you can pick any key to "
               "hold.")),
            ("voice", _("More mics and headphones work"),
             _("Bluetooth mics, audio interfaces with many inputs and one-channel headphones "
               "work now.")),
            ("check", _("Fewer freezes"),
             _("A slow drive or a stuck sound device holds up the window and your sounds less.")),
        ), "hotkeys", _("Open Hotkeys")),
        Note("2.18.0", _("Play sounds by number, and resize your overlay"), (
            ("play", _("Play by number"),
             _("Turn it on in Settings → Hotkeys, then hold Alt and type the number on a "
               "sound's card. It works in games too.")),
            ("star_filled", _("Resize your overlay"),
             _("In Edit overlay, drag a side or a corner, or type an exact size.")),
            ("voice", _("Your mic fixes itself after updates"),
             _("The mic effect repairs itself, with no click and no Windows prompt.")),
            ("sounds", _("Sounds that can't load try again"),
             _("Press one again when its drive or OneDrive is back. No restart needed.")),
            ("check", _("Uses less memory"),
             _("The Voice tab, Settings and Edit sound give memory back a minute after you "
               "leave them.")),
        ), "hotkeys", _("Open Hotkeys")),
        Note("2.17.0", _("A steadier mic set-up, and a new Sounds page"), (
            ("voice", _("Straight into my mic works on more mics"),
             _("It recovers by itself when Windows' sound gets stuck.")),
            ("play", _("Check your Send to"),
             _("Did 2.16.0 switch you to Voicemeeter by mistake? Go to Setup, then Send to, and "
               "pick the cable.")),
            ("sounds", _("New player and mixer"),
             _("The Sounds page has one shared panel for both.")),
            ("star_filled", _("Share your overlay"),
             _("Put your layout in Community, or send it as a code.")),
            ("check", _("Fewer freezes"),
             _("The window holds up better on slow or busy PCs.")),
        )),
        Note("2.16.0", _("Build your own overlay, and more for Twitch"), (
            ("play", _("Build your own overlay"),
             _("Edit overlay lets you move, resize and colour everything in the in-game overlay, "
               "and pick which sounds it shows. A gamepad works too.")),
            ("voice", _("Connect Twitch does more"),
             _("Follows, subs, cheers and channel points can play a sound or say a line, and each "
               "one has a Test button.")),
            ("star_filled", _("More sites in Community"),
             _("Search Myinstants, Freesound and SoundBible right in the app, and add what you "
               "like.")),
            ("sounds", _("Go back to an older version"),
             _("Edit sound now keeps every change you save to a sound. Open History to take one "
               "back.")),
            ("check", _("Smoother when your PC is busy"),
             _("Songs no longer go silent when your drive is busy, and the window holds up less.")),
        ), "overlay", _("Open Overlay")),
        Note("2.15.1", _("Speak in English, and fewer set-up snags"), (
            ("voice", _("Speak in English"),
             _("Speak in can now turn what you say in French, Spanish or another language into "
               "English for the others.")),
            ("play", _("Stop all sounds"),
             _("A new hotkey stops your sounds and empties Up next, and leaves the radio and "
               "your voices on.")),
            ("voice", _("Your mic list keeps up"),
             _("A mic you plug in or switch on in Windows shows up by itself, and one you "
               "switch off leaves the list.")),
            ("check", _("Clearer set-up"),
             _("The Setup tab says when the virtual cable's mic side is off in Windows, and "
               "Pocket TTS installs when your Windows name has letters like é.")),
        )),
        Note("2.15.0", _("Autoplay, and new ways to edit sounds"), (
            ("play", _("Autoplay"),
             _("Let your sounds play by themselves: shuffled, on a schedule or after an event. "
               "It has its own tab.")),
            ("sounds", _("Cut and combine sounds"),
             _("Edit sound can cut a part out of the middle. Right-click a sound to combine it "
               "with others.")),
            ("voice", _("Hear the difference"),
             _("Mic settings can record 5 seconds of your mic and play it back before and "
               "after the changes.")),
            ("sounds", _("Song info goes inside the file"),
             _("A downloaded sound now keeps its link and channel inside the file, so anyone "
               "you send it to can see them. You can switch that off in Settings → Data & "
               "quality.")),
            ("check", _("Fewer gaps and crashes"),
             _("Small MP3s no longer get tiny silent gaps, and a Clean mic crash and a "
               "freezing file window are fixed.")),
        )),
        Note("2.14.1", _("Fixes for saving edits and adding sounds"), (
            ("sounds", _("Save over the original as MP3"),
             _("Version 2.14.0 saved damaged, crackling files. If you saved over a sound with "
               "it, restore the old file from the Recycle Bin and save the edit again.")),
            ("check", _("Add sounds"),
             _("Windows' file window opens again instead of freezing the app.")),
        )),
        Note("2.14.0", _("Preview before you add, and a lighter app"), (
            ("play", _("Preview search results"),
             _("Sounds you find in the search have a Preview button: only you hear it, before "
               "you play or add the sound.")),
            ("sounds", _("Settings are easier to get around"),
             _("Related settings sit together, and Sections jumps straight to a heading on a "
               "long page.")),
            ("check", _("Less memory, fewer crashes"),
             _("Onion Board gives memory back when you close things, and several crashes and "
               "mic set-up failures are fixed.")),
        )),
        Note("2.13.0", _("A cleaner mic, and your sounds where you want them"), (
            ("voice", _("Clean mic is on for everyone"),
             _("Clean mic now starts on and takes fans, keyboard clicks and a TV out of your "
               "mic. Find it in Settings → Audio.")),
            ("sounds", _("Keep your sounds in any folder"),
             _("Settings → Storage can move your sounds to another drive or a synced folder, "
               "sorted into folders or all in one.")),
            ("play", _("Preview a sound before others hear it"),
             _("Right-click a sound and open Audio to give it its own volume for you and for "
               "everyone else, or pick Preview privately before you play it into a call.")),
            ("star_filled", _("New sounds from members"),
             _("Community shows the newest member sounds with filters, and you can pick a "
               "mascot cover when you share one.")),
        ), "audio", _("Open Audio")),
        Note("2.12.0", _("A faster audio engine and voices of your own"), (
            ("check", _("Fewer cut-outs, less CPU"),
             _("Your sounds, the radio and your mic now run in a new C++ audio engine, so a "
               "busy game or a slower PC cuts them out far less, and the app uses less CPU "
               "and memory.")),
            ("voice", _("Train, copy or download a voice"),
             _("Train an AI voice from about 10 minutes of clips, make a sound say something "
               "in the voice from a 10-second clip, or download 41 Kokoro and 100 Piper "
               "voices to read what you type.")),
            ("voice", _("New silly pitch voices"),
             _("Rollercoaster, Helium leak, Pitch roulette, Staircase and Shouty squeak bend "
               "your pitch around while you talk.")),
            ("sounds", _("A space limit for your sounds"),
             _("Settings → Storage shows how much room your sounds take and lets you set a "
               "limit, pick the sound quality and shrink the sounds you already have.")),
        ), "storage", _("Open Storage")),
        Note("2.11.0", _("Christmas theme, AI voice design, and a lighter app"), (
            ("star_filled", _("Christmas theme, for December only"),
             _("Pine green, berry red and gold with snowflakes, plus festive outfits for Bun "
               "and Hoot. Pick it before the end of December and it's yours to keep.")),
            ("voice", _("Describe a voice, plus 41 new voices"),
             _("Click Describe a voice in the Voice tab to build a voice from a short "
               "description, try 20 new AI voices and 21 new offline presets, and see the "
               "full signal flow in Edit voice.")),
            ("check", _("Resource monitor and lighter storage"),
             _("Check CPU, RAM and sounds in RAM from the toolbar, free memory with Release "
               "RAM, and cap cache size for big libraries in Settings.")),
            ("play", _("Faster startup and instant link cards"),
             _("Onion Board starts faster, and pasting a YouTube link shows its card right "
               "away so Play and Add start sooner.")),
        ), "appearance", _("Open Appearance")),
        Note("2.10.0", _("Voices you can layer"), (
            ("voice", _("Mix in a voice"),
             _("The whole voice now goes on top of yours. Turn it down or take it off "
               "whenever you like.")),
            ("play", _("Switches in the overlay"),
             _("In the in-game overlay, press L, M or V for Live, your mic and your "
               "voice.")),
            ("check", _("Fewer cut-outs"),
             _("Your headphones cut out less, and the app stays open when your monitors "
               "turn off.")),
        )),
        Note("2.9.9", _("A new Advanced voice editor"), (
            ("voice", _("Advanced voice editing"),
             _("Edit voice has an Advanced tab: search for effects, type exact values and "
               "use an equalizer.")),
            ("voice", _("More voices for Harmony and Chorus"),
             _("Harmony can stack up to four voices, and Chorus up to eight copies of your "
               "voice.")),
            ("check", _("Fewer freezes on a busy PC"),
             _("Long songs no longer freeze the window, and searches work again when a virus "
               "scanner holds the downloader.")),
        )),
        Note("2.9.8", _("Fewer freezes on a busy PC"), (
            ("check", _("Smoother when memory is low"),
             _("The window freezes far less often on a PC that is short of memory.")),
        )),
        Note("2.9.7", _("Fewer freezes on a busy PC"), (
            ("play", _("Long sounds start at once"),
             _("Pressing a pad for a long sound no longer freezes the window while a slow "
               "drive reads it.")),
            ("check", _("Smoother when memory is low"),
             _("The window freezes far less often on a PC that is short of memory.")),
        )),
        Note("2.9.6", _("A simpler Community tab, and mics with the same name"), (
            ("mic", _("Mics with the same name"),
             _("Two mics with the very same name can each be picked now: the second one "
               "shows as \"#2\".")),
            ("sounds", _("A simpler Community list"),
             _("Community sounds are one line each now, and voice cards show their whole "
               "description.")),
            ("play", _("Hear the volume line"),
             _("In Edit sound, dragging the volume line changes the sound while it plays.")),
        )),
        Note("2.9.5",_("Fewer freezes, and more mics that work"), (
            ("mic", _("More mics work"),
             _("The mic effect now works on more USB mics that it couldn't use before.")),
            ("check", _("Hotkeys come back"),
             _("If your hotkeys stop working, Onion Board starts them again by itself.")),
            ("play", _("Less waiting"),
             _("Onion Board starts faster on a slow connection, and picking a big picture "
               "for a sound no longer freezes the window.")),
        )),
        Note("2.9.4", _("Lighter on your PC, and a smoother mic set-up"), (
            ("voice", _("Less CPU for effects"),
             _("Voice effects, sounds at another speed and AI voices take less of your PC, "
               "and sound the same.")),
            ("mic", _("Mic set-up"),
             _("When Windows blocks Onion Board in your mic, the mic card says why and "
               "offers the virtual cable instead of a repair that can't work.")),
            ("check", _("Hotkeys and typing"),
             _("A Ctrl+Alt hotkey no longer also types into the search box.")),
        )),
        Note("2.9.3", _("More mic fixes"), (
            ("mic", _("No false “Not running”"),
             _("The mic card no longer says Not running while Onion Board is working on "
               "your mic, so there's nothing to repair.")),
            ("check", _("Restart now"),
             _("Restarting your PC from Onion Board no longer freezes the window first.")),
        )),
        Note("2.9.2",_("More mic fixes"), (
            ("mic", _("Virtual mics"),
             _("On a virtual mic made by another app, like NVIDIA Broadcast, the set-up says "
               "sooner to use the virtual cable.")),
            ("mic", _("No false “Not running”"),
             _("The mic card no longer says Not running while Onion Board is working on "
               "your mic, so there's nothing to repair.")),
        )),
        Note("2.9.1",_("A fix for the mic card"), (
            ("mic", _("No false “Not running”"),
             _("The mic card no longer says Not running while Onion Board is working on "
               "your mic, so there's nothing to repair.")),
        )),
        Note("2.9.0",_("Lighter on your PC, and one look for every box"), (
            ("play", _("Lighter on your PC"),
             _("Effects, voices and Clean mic use much less CPU, so your mic cuts out less "
               "for others.")),
            ("check", _("One look for every box"),
             _("Guides, questions and pop-ups share one card look, with buttons that say "
               "what they do.")),
            ("sounds", _("Move to category"),
             _("Right-click a pad and pick Move to category, or drag it onto a category's "
               "tab.")),
        )),
        Note("2.8.2", _("Test voice, a simpler Setup and a lighter Radio"), (
            ("voice", _("Test voice"),
             _("In Edit voice: hear it in your headphones. Nobody else hears your mic until "
               "you stop.")),
            ("check", _("Setup is simpler"),
             _("Your mic and how your sounds get in are one card now, and the guide is "
               "shorter.")),
            ("play", _("Radio is lighter"),
             _("It no longer keeps a slower PC busy once a station has zoomed the map in.")),
        )),
        Note("2.8.1", _("AI voices on new PCs, and a volume line"), (
            ("check", _("AI voices and languages on a new PC"),
             _("They install and start even when Windows hasn't got Microsoft's C++ "
               "runtime.")),
            ("shield", _("Your PC's sound stays out of calls"),
             _("If Windows switches your sound to the virtual cable, it's put back, and "
               "Apps sends nothing until you click Send.")),
            ("voice", _("Edit voice for AI voices"),
             _("Every voice changer effect works on an AI voice, and each AI voice keeps "
               "its own.")),
            ("play", _("A volume line in Edit sound"),
             _("Click the line to add a point, drag the points and curve the slope between "
               "two.")),
        )),
        Note("2.8.0", _("New voices, Edit sound Advanced and free sound packs"), (
            ("voice", _("New voices"),
             _("Cat, Dog, Farm, Kazoo, Drum kit, 8-bit and more, plus twelve new AI voices. "
               "Every voice you turn on gets its own bar with pause and ✕.")),
            ("play", _("Edit sound: Advanced"),
             _("A big waveform, Undo and Redo, your own presets, and splices you can mark, "
               "play and turn into new pads. Changes play at once on a playing sound.")),
            ("sounds", _("Free sound packs"),
             _("Search the packs, preview them, and add meme, gaming, TV, anime and "
               "sports sounds.")),
            ("mic", _("Tips point to Clean mic"),
             _("Where Onion Board says to switch off an app's noise suppression, it now "
               "points to Clean mic on the Voice tab: it takes the noise out of your mic "
               "before your sounds are mixed in.")),
            ("check", _("Fix Discord turns on Clean mic"),
             _("It switches Discord's noise suppression off and Clean mic on, so your "
               "voice stays clean and your sounds get through.")),
        )),
        Note("2.7.3", _("Mic settings, new presets and new games with Bun"), (
            ("mic", _("Mic settings for Clean mic"),
             _("The cog next to Clean mic on the Voice tab: input volume, noise suppression "
               "and presets like Loud room. It cuts out desk bumps and low hum too.")),
            ("play", _("A Volume slider in Live controls"),
             _("It goes up to 400 %. New presets too: Nightcore, Slowed + reverb, Bass "
               "boosted, Chipmunk and more.")),
            ("sounds", _("Finds a sound you already have"),
             _("Add a sound that's on your board already and it jumps to it, ringed in "
               "yellow.")),
            ("bun", _("Three new games with Bun"),
             _("Dodgeball, Home run and Whack-a-Bun. He gets quicker as you score.")),
        )),
        Note("2.7.0", _("Twitch, Stream Deck and achievements"), (
            ("play", _("Connect Twitch"),
             _("Channel points, cheers, raids and chat commands play your sounds. No bot "
               "needed.")),
            ("plus", _("A Stream Deck plugin"),
             _("Add a Play sound key and pick the sound from a list. The Streamer guide in "
               "Settings → Remote links to it.")),
            ("star_filled", _("56 achievements"),
             _("Each one has its own Bun badge. They're counted on your PC only.")),
            ("check", _("Lite mode for slower PCs"),
             _("Settings → Appearance: animations hold still, and AI voices use a lighter "
               "model.")),
        ), "remote", _("Open Remote")),
        Note("2.6.0", _("A Halloween theme, and Bun comes alive"), (
            ("ghost", _("Halloween theme, for October only"),
             _("Pumpkin orange, witch purple and cobwebs, with Bun and Hoot in witch's "
               "hats. Pick it by 31 October and it's yours to keep.")),
            ("bun", _("Bun and Hoot come alive"),
             _("Bun does a new act on every loading screen. Click Bun or Hoot and they "
               "talk like their theme's character.")),
            ("star_filled", _("Rare loading screens"),
             _("Watch for Golden, Ice, Galaxy and Rainbow Bun. Rainbow Bun appears only "
               "once in 50,000 starts.")),
        ), "appearance", _("Open Appearance")),
        Note("2.5.0", _("Effects behind your voice, and new voices"), (
            ("voice", _("Effects on any voice"),
             _("The voice bar's Effects button puts rain, a crowd, a fire or a sound from "
               "your board behind your voice.")),
            ("sounds", _("Community"),
             _("Share your voices and voice combos with everyone, and get theirs.")),
            ("plus", _("19 new voices"),
             _("13 new voice changer voices and 6 new AI voices.")),
            ("play", _("Bun and Hoot redrawn"),
             _("A softer storybook look, and their own look in every theme.")),
        ), "appearance", _("Open Appearance")),
        Note("2.4.0", _("Voices on your sounds, and hotkeys in games"), (
            ("voice", _("Say any sound in a voice"),
             _("Right-click a pad, open Effects and pick a Voice: any voice changer voice, "
               "AI voice or saved voice combo. Your original file is never changed.")),
            ("check", _("Hotkeys work in your game"),
             _("Press a hotkey in a game and the game still gets the key while your sound "
               "plays. Settings → Hotkeys → Keys in games turns that off.")),
            ("sounds", _("The Store is now Free sounds"),
             _("Every sound in it is free, and Myinstants' sounds are in it now. The Chat "
               "tab is gone.")),
            ("play", _("Bun dances to your music"),
             _("In Bun mode he dances in the song's style, and every theme has its own "
               "little skit.")),
        ), "hotkeys", _("Open Hotkeys")),
        Note("2.3.0", _("A hotkey for every voice"), (
            ("voice", _("Switch voices mid-call"),
             _("Right-click a voice's card → Set a hotkey… and that key turns the voice "
               "on. The tray menu can switch voices too.")),
            ("mic", _("Your voice at one volume"),
             _("Loud or quiet, your friends hear you at one level. Untick Keep my voice "
               "at one volume to switch it off.")),
            ("plus", _("483 more free sounds"),
             _("Free sound packs has a new General pack: memes, game show, animals, "
               "horror and more.")),
        )),
        Note("2.2.0", _("Updates install themselves"), (
            ("download", _("No more update buttons"),
             _("A new version downloads and installs while Onion Board opens. Untick "
               "Install updates by themselves in Settings → Updates to be asked first.")),
            ("stop", _("Stop means stop"),
             _("Stop all cuts off echo and reverb too, and the radio goes quiet the "
               "moment you press Stop.")),
            ("voice", _("AI voices in one click"),
             _("Click an AI voice and it's on. No more pressing Start.")),
        ), "updates", _("Open Updates")),
    )


def notes() -> tuple[Note, ...]:
    """Every note, newest first."""
    return recent() + NOTES


# before 2.0, newest first: English only (docs/TRANSLATING.md)
NOTES = (
    Note("1.9.20", "Sort your pads, and a list view", (
        ("plus", "Sort and list your pads",
         "The button by the search box sorts A–Z, Newest or Most played, or shows the "
         "pads as one-line rows with their hotkeys."),
        ("plus", "Quick volume and more on a pad",
         "Ctrl + mouse wheel over a pad sets its volume; right-click now has Rename, "
         "Duplicate and Show the file."),
        ("check", "Search in Settings",
         "A box above the categories finds a setting by any word (Ctrl+F)."),
    )),
    Note("1.9.9", "Your language, and fewer freezes", (
        ("plus", "Pick your language",
         "Settings → Appearance → Language: 32 languages, each in its own name, with a "
         "search."),
        ("check", "Fewer freezes",
         "A headset dropping out, a slow disk or a theme switch no longer freezes the "
         "window."),
        ("shield", "Says which app skips your sounds",
         "With Straight into my mic, the warning bar names an app that records the mic "
         "raw and so hears none of your sounds."),
    ), page="appearance", page_label="Pick a language"),
    Note("1.9.8", "Lighter, and a Discord to join", (
        ("check", "Uses less memory",
         "The 3D globe is gone (the flat map stays), so the app and its download are much "
         "smaller and it holds far less memory and fewer threads while it sits there."),
        ("shield", "Discord's automatic sensitivity is caught too",
         "It kept cutting songs out in bursts in calls. The Fix Discord bar now says when "
         "it's on and how to switch it off."),
        ("plus", "Join the Discord",
         "Chat, get help and hear about new versions: Join the Discord is in Settings and "
         "the tray menu."),
    )),
    Note("1.9.7", "Your sounds get through Discord again", (
        ("shield", "Discord no longer wipes out your sounds",
         "Discord's noise suppression, Studio profile and Advanced Voice Activity were "
         "cutting your sounds on Straight into my mic. A bar now says when one is on, "
         "and Fix Discord shows what to switch."),
        ("voice", "Six new AI voices",
         "All voices shows every voice as a card with a sample, and Make your own voice "
         "blends two of them."),
        ("mic", "Record a sound",
         "The new Record button records your mic or whatever is playing; cut the ends "
         "and save it as a pad."),
    )),
    Note("1.9.6", "A new voice, and faster fixes", (
        ("voice", "Secret detective",
         "A disguised TV voice: yours plus a lined-up copy a fifth lower, thin and boxy "
         "with a metallic ring. Every voice now has its own picture."),
        ("sliders", "More ways to shape a voice",
         "Tone has a Mid slider; Pitch & voice has Gap between voices, Blur on the new "
         "voice and Voice size on my voice too. Your saved voices sound as before."),
        ("shield", "Important fixes get a banner",
         "When an update fixes something serious, a banner says what and offers Update "
         "now. Updates are checked every 6 hours."),
    )),
    Note("1.9.5", "Only the tabs you use", (
        ("sounds", "Switch off the tabs you don't use",
         "Settings → Tabs: untick Radio, Apps, Triggers or Voice and that tab is gone and "
         "doesn't load at all, so nothing of it runs. Tick it again to bring it back."),
        ("mic", "No voice gaps in your mic",
         "With your sounds going straight into your mic, your voice no longer drops out "
         "or stutters when the PC is busy."),
        ("check", "Trigger sounds clear on time",
         "With Onion Watch 0.8.0, its Playing now bar clears the moment a trigger's "
         "sound ends."),
    ), "tabs", "Open Tabs"),
    Note("1.9.4", "A clip editor that behaves", (
        ("edit", "Copy and paste you can see",
         "A click in the clip editor places the cursor, Ctrl+V says what it pasted and "
         "where, and pasting straight after copying puts a second copy in after it."),
        ("wave", "No more minutes of silence",
         "Left open while nothing plays, the editor keeps only what the program actually "
         "played: long gaps close up to half a second."),
        ("shield", "A sturdier phone remote",
         "Onion Pocket's connection can't be flooded by another device on your Wi-Fi, "
         "and its key never goes in a web address."),
        ("shield", "Phone remote stays off public Wi-Fi",
         "On a network Windows calls Public (a café, a hotel), the phone remote doesn't "
         "listen at all, and it switches itself off if the network turns Public."),
        ("shield", "Your phone's key never crosses the Wi-Fi",
         "With Onion Pocket 0.2.2 each tap is signed instead of carrying the key, so "
         "nobody on your Wi-Fi can copy it or replay a tap. Older versions still work."),
        ("plus", "Add-ons in one place",
         "Settings → Add-ons & help lists Onion Watch and Onion Pocket, each with Check "
         "for updates, Report a problem, Reinstall and Remove. Your triggers and "
         "paired phones are kept."),
    )),
    Note("1.9.3", "Your mic, start to finish", (
        ("check", "No cable box ticked for you",
         "The installer no longer ticks the virtual cable: your sounds go straight into "
         "your mic. Tick it only if you'd rather use the cable."),
        ("mic", "Guides that name your mic",
         "The setup guide and the Discord and game steps now say to keep your own mic, "
         "and name it, instead of telling you to pick CABLE Output."),
        ("cable", "Don't need the cable? Remove it",
         "Once your sounds are in your mic, the Setup tab offers to uninstall the "
         "virtual cable. Keep it if another program uses it."),
    ), "", ""),
    Note("1.9.1", "Your sounds go straight into your mic", (
        ("mic", "The main way now, for everyone",
         "Onion Board puts your sounds into the mic Discord and games already use. On the "
         "Setup tab it's one click (Windows asks once); until then nothing changes."),
        ("cable", "The cable keeps working",
         "If you have the virtual cable, it still gets everything too, so a voice app set "
         "to it keeps hearing you. You can set it back to your normal mic any time."),
    ), "", ""),
    Note("1.9.0", "No virtual cable needed", (
        ("mic", "Straight into your mic",
         "Setup → Straight into my mic instead: one click, and Discord and games hear "
         "your sounds through the mic they already use. Nothing to pick there."),
        ("sliders", "Everything still works",
         "Voice changer, mic volume, gate, ducking and mute all work the same, and the "
         "virtual cable is still there if you'd rather keep it."),
        ("check", "Simpler and smoother",
         "Who's listening is now four modes: Game, Voice chat, Clean and Advanced. And "
         "searching, scrolling, sliders and the Radio tab no longer lag."),
    ), "", ""),
    Note("1.8.0", "AI voices and a clip editor", (
        ("voice", "Talk as someone else",
         "Voice tab → Get AI voices: six characters that turn your voice into theirs, "
         "live, on your own PC. Your words and timing, another person's voice."),
        ("apps", "Clip any program's sound",
         "Apps tab → Clip editor under a program's card keeps its last minute. Pick the "
         "funny bit, then save it as a sound or send it straight to the call."),
        ("check", "Lighter and smoother",
         "Long sounds use far less memory, the radio no longer skips as a station "
         "starts, and clicking the theme that's already on no longer freezes the app."),
    )),
    Note("1.7.2", "The radio and the sound on your phone", (
        ("radio", "Run the radio from your phone",
         "Onion Pocket 0.2.0 has a Radio tab: your favourite, recent and popular stations "
         "or a search, play and stop, a random station, go live, and the radio's volume."),
        ("sliders", "Speed, pitch and effects too",
         "Its Sound tab changes the speed, pitch, bass and effects of what's playing, and "
         "who's listening. Stream Deck buttons can do all of it as well (/api/help)."),
    ), "remote", "Open Remote"),
    Note("1.7.1", "Onion Pocket stays up to date", (
        ("cable", "Update Onion Pocket from Settings",
         "When a newer Onion Pocket is out, Settings → Remote offers it in one click. "
         "Your phones stay paired."),
        ("triggers", "Alarms on your phone",
         "While an Onion Watch trigger rings, its pad lights up on your phone, and "
         "stopping it there stops the alarm."),
    ), "remote", "Open Remote"),
    Note("1.7.0", "Your own highlight colour", (
        ("palette", "Pick any colour",
         "Settings → Appearance → Highlight colour: slide along the rainbow or pick any "
         "colour for live tabs and the Live button. Theme's colour puts it back."),
        ("play", "A longer play bar",
         "The bar under your pads now starts right after the sound's name, so short "
         "names don't leave a big empty gap."),
    ), "appearance", "Open Appearance"),
    Note("1.6.9", "Your pads on your phone", (
        ("cable", "Onion Pocket, a free add-on",
         "Settings → Remote → Get Onion Pocket. Scan the code with your phone's camera "
         "and tap a pad on the phone: it plays here. Nothing to install on the phone."),
        ("shield", "Only your home Wi-Fi",
         "It's off until you switch it on, only phones on your own network with the "
         "code's key can use it, and it can never touch your mic."),
        ("check", "Fixes",
         "Dozens of small fixes from a full code audit, and Settings opens faster."),
    ), "remote", "Open Remote"),
    Note("1.6.7", "A much better voice changer", (
        ("voice", "Sounds like a person, not a cartoon",
         "Natural sound and Voice size on the Voice tab, mic clean-up on to start with, "
         "and new voices: Female, Male, Talkbox, Autotune, Masked caller and more."),
        ("sliders", "Click anywhere on a slider",
         "Every slider jumps straight to where you click its bar; no need to grab the "
         "circle."),
        ("check", "Fixes",
         "Space pauses the sound you're on instead of restarting it, live tabs glow "
         "green, and getting Onion Watch shows its real progress."),
    )),
    Note("1.6.6", "Coming from another soundboard?", (
        ("sounds", "Bring your sounds over",
         "Backup → Import from another soundboard copies in your Soundpad, Resanance, "
         "Soundux or EXP Soundboard sounds, with their names, categories and hotkeys. "
         "Your old app keeps its own copies."),
        ("check", "Fixes",
         "Quitting with Onion Watch watching no longer ends in a crash report, and the "
         "Triggers tab counts all your triggers past 50."),
    )),
    Note("1.6.5", "Your privacy, your call", (
        ("shield", "A switch for everything that goes online",
         "Settings → Privacy & security lists each thing Onion Board connects to: sound "
         "search per site, radio, update checks, add-ons, voice downloads. Switch off what "
         "you don't use, or turn on Offline mode and it never goes online."),
        ("cable", "Hide your address",
         "Settings → Connection: send the app's connections through your own proxy, or "
         "through Tor (an optional download from the Tor Project), so sites and radio "
         "stations don't see where you are."),
        ("radio", "See every connection",
         "Settings → Connection → Network activity shows each connection the app makes "
         "and why. Saving that history between starts is up to you."),
        ("wave", "Quieter by default",
         "The radio maps ship with the app, secure streams come first, the radio only "
         "counts your plays if you ask it to, and update checks no longer send your "
         "version."),
        ("live", "No virtual cable needed",
         "Setup → Devices → Send to others through: the virtual cable (as before), "
         "another device (Voicemeeter, a mixer, anything OBS captures) or nowhere (only "
         "you hear your sounds). With the last two it never asks you to install the cable."),
    ), "privacy", "Open Privacy && security"),
)


def unseen(seen: str) -> list[Note]:
    """The notes for versions newer than `seen` (none past this one), newest first."""
    return [n for n in notes()
            if updates.newer(n.version, seen or "0") and not updates.newer(n.version)]


def current() -> Note:
    """This version's note: the newest one not past it (the next release's note may land
    before its bump), for the header's version."""
    return next(n for n in notes() if not updates.newer(n.version))


class WhatsNewDialog(QDialog):
    """The notes in `notes`; its button opens Settings on that page (mw.setctl.open_settings)
    after this closes. `updated`: it follows an update the app installed itself."""

    def __init__(self, mw, notes: list[Note], updated: bool = False):
        super().__init__(mw)
        fit.watch(self)
        self.mw = mw
        self.page = ""   # set when they pressed the settings button
        self.setWindowTitle(_("What's new"))
        self.setMinimumWidth(SMALL_W)
        shown, rows = [], 0   # newest first, MAX_ITEMS rows at most: an update over
        for note in notes:    # several versions stays short
            if shown and rows + len(note.items) > MAX_ITEMS:
                break
            shown.append(note)
            rows += len(note.items)
        notes = shown
        # the shared frame: Bun, the headline, the version line, a point per note
        f = self.frame = framed(self, notes[0].headline, (
            _("Updated to Onion Board {version}. Here's what's new.", version=__version__)
            if updated else _("What's new in Onion Board {version}.", version=__version__)))
        self.points = [f.add_point(icon, title, text)
                       for note in notes for icon, title, text in note.items[:MAX_ITEMS]]
        f.body.addStretch(1)   # any spare height goes here, not between the rows
        chat = self.discord_link = QLabel(   # the theme's colour: Qt's own blue is dark
            f'<a href="{feedback.DISCORD_URL}" style="color: {theme.T["accent_link"]};">'
            f'{_("Chat about it on Discord")}</a>')
        chat.setObjectName("hint")
        chat.setToolTip(_("The Onion Board Discord server, in your browser"))
        chat.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse
                                     | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        chat.setOpenExternalLinks(True)
        notes_btn = QPushButton(_("Full release notes"))
        notes_btn.setToolTip(_("This version's page on GitHub, in your browser"))
        notes_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(
            f"https://github.com/{updates.REPO}/releases/tag/v{__version__}")))
        more = QHBoxLayout()   # the way to more: the release notes and the chat link
        more.setSpacing(12)
        notes_btn.setAutoDefault(False)
        more.addWidget(notes_btn)
        more.addWidget(chat)
        more.addStretch(1)
        f.body.addSpacing(2)
        aligned(f, more)
        page = next((n for n in notes if n.page), None)
        if page is not None:
            go = f.add_button(page.page_label, primary=True)   # the main button first
            go.clicked.connect(lambda: self._open(page.page))
            self.settings_btn = go
        close = f.add_button(_("Close"), primary=page is None)
        close.clicked.connect(self.reject)

    def showEvent(self, ev):
        super().showEvent(ev)
        # Qt's first guess ignores how the hints wrap: as tall as the text, no taller
        self.resize(self.width(), fit.needed_height(self, self.width()))

    def _open(self, page: str):
        self.page = page
        self.accept()
