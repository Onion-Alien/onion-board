"""Settings → Achievements (under Show advanced): every achievement as a tile, its badge
in its rarity's colour (the rare loading screens' colours), hidden ones as ??? until
earned. The counting is soundboard.core.community.achievements; this page only shows it, with
each tile's points and the score so far at the top.

A badge is Bun drawn in a scene for it (badges.py) unless a picture
for it is in assets/art/achievement-<id>.png (art.ART_DIR, which the installed build
carries): then that's shown, greyed while locked."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QDateTime, QLocale, QRect, QRectF, QSignalBlocker, QSize, Qt, Slot
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath,
                           QPen, QPixmap)
from PySide6.QtWidgets import (QGridLayout, QLabel, QLayout, QSizePolicy,
                               QVBoxLayout, QWidget)

from shiboken6 import isValid as qt_valid

from soundboard.core.community import achievements as ach
from soundboard.core.reports import usage
from soundboard.i18n import _, ngettext
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.panels.panel import hint_label
from soundboard.features.settings import Page
from soundboard.features.settings import badges
from soundboard.features.settings.badges import TIER_SPLASH, tier_colour
from soundboard.features.settings.pagelayout import SettingsPage
from soundboard.ui.kit.visuals import art
from soundboard.ui.kit.layout.responsive import settled
from soundboard.ui.kit.layout.steadyscroll import sided

TILE_W = 250   # the narrowest a tile gets; they share each row's width
BADGE = 56


def tier_name(tier: str) -> str:
    if tier in TIER_SPLASH:
        from soundboard.ui.bun.brand import splash
        return splash.tier_name(TIER_SPLASH[tier])
    return _("Common")


def texts() -> dict[str, tuple[str, str]]:
    """Each achievement's name and what earns it."""
    return {
        "first_blood": (_("First Blood"), _("Play your first sound.")),
        "spammer": (_("Spammer"), _("Play 1,000 sounds.")),
        "menace": (_("Menace"), _("Play 10,000 sounds.")),
        "collector": (_("Collector"), _("Add 100 sounds.")),
        "hoarder": (_("Hoarder"), _("Add 250 sounds.")),
        "dragon_hoard": (_("Dragon's Hoard"), _("Add 1,000 sounds.")),
        "new_voice": (_("New Voice, Who Dis?"), _("Talk through the voice changer for 1 hour.")),
        "voice_actor": (_("Voice Actor"), _("Talk through the voice changer for 10 hours.")),
        "method_actor": (_("Method Actor"), _("Talk through the voice changer for 100 hours.")),
        "station_hopper": (_("Station Hopper"), _("Play 100 different radio stations.")),
        "radio_head": (_("Radio Head"), _("Play 1,000 different radio stations.")),
        "critic": (_("Critic"), _("Upvote 10 sounds in the Store.")),
        "tastemaker": (_("Tastemaker"), _("Upvote 100 sounds in the Store.")),
        "regular": (_("Regular"), _("Open Onion Board on 30 different days.")),
        "veteran": (_("Veteran"), _("Open Onion Board on 365 different days.")),
        "golden_bun": (_("Golden Bun"), _("See the Golden Bun loading screen.")),
        "ice_bun": (_("Ice Bun"), _("See the Ice Bun loading screen.")),
        "galaxy_bun": (_("Galaxy Bun"), _("See the Galaxy Bun loading screen.")),
        "rainbow_bun": (_("Rainbow Bun"), _("See the Rainbow Bun loading screen.")),
        "catch_em_all": (_("Full Set"), _("See the Golden, Ice and Galaxy Bun loading screens.")),
        "gamer_bun": (_("Gamer"), _("Beat Bun at Pong.")),
        "sore_loser": (_("Sore Loser"), _("Lose to Bun at Pong.")),
        "arcade_rat": (_("Arcade Rat"), _("Play all four of Bun's games.")),
        "rise_and_shine": (_("Rise and Shine"), _("Wake Bun up when he's asleep.")),
        "chatterbox": (_("Chatterbox"), _("Get Bun to talk 50 times.")),
        "who_hoots": (_("Who Hoots?"), _("Get Hoot to say something.")),
        "bun_mode": (_("Bun Mode"), _("Turn the mini player into Bun.")),
        "panic_button": (_("Panic Button"), _("Use Stop all 50 times.")),
        "silent_but_deadly": (_("Silent But Deadly"),
                              _("Play a sound with the sound volume at 0%.")),
        "gremlin": (_("3 AM Gremlin"), _("Play a sound between 3 and 4 in the morning.")),
        "pack_rat": (_("Pack Rat"), _("Add every free sound pack.")),
        "defector": (_("Defector"), _("Bring a board over from another soundboard.")),
        "clip_it": (_("Clip It"), _("Save a clip of what just played.")),
        "producer": (_("Producer"), _("Cut a program's sound in the clip editor.")),
        "link_grabber": (_("Link Grabber"), _("Add a sound from a link.")),
        "hotkey_hero": (_("Hotkey Hero"), _("Give 10 sounds a hotkey.")),
        "second_chances": (_("Second Chances"), _("Bring something back from Recently deleted.")),
        "mic_check": (_("Mic Check"), _("Record a sound of your own.")),
        "puppet_master": (_("Puppet Master"),
                          _("Send other programs' sound to others for 10 hours.")),
        "shapeshifter": (_("Shapeshifter"), _("Try 25 different voices.")),
        "mad_scientist": (_("Mad Scientist"), _("Save a voice of your own.")),
        "polyglot": (_("Polyglot"), _("Speak in another language.")),
        "robot_mouth": (_("Robot Mouth"), _("Make an AI voice of your own.")),
        "dice_roll": (_("Dice Roll"), _("Roll a random voice 20 times.")),
        "world_tour": (_("World Tour"), _("Play radio stations from 25 countries.")),
        "night_owl": (_("Night Owl"), _("Keep the radio on for 3 hours straight.")),
        "contributor": (_("Contributor"), _("Share a sound in the Store.")),
        "fashionista": (_("Fashionista"), _("Try 10 themes.")),
        "rainbow_road": (_("Rainbow Road"), _("Try every theme.")),
        "seasons": (_("Seasons"), _("Open Onion Board in every month of the year.")),
        "onion_onion": (_("Onion in an Onion"), _("Go online through Tor.")),
        "off_the_grid": (_("Off the Grid"), _("Switch on Offline mode.")),
        "remote_control": (_("Remote Control"), _("Play a sound from your phone.")),
        "streamer": (_("Streamer"), _("Have a chat command play a sound.")),
        "watcher": (_("Watcher"), _("Have an Onion Watch trigger go off.")),
        "no_life": (_("No Life"), _("Keep Onion Board open for 24 hours straight.")),
        "onion_poke": (_("Don't Poke the Onion"), _("Poke the Onion Alien.")),
        "onion_tears": (_("Onion Tears"), _("Poke the Onion Alien until he cries.")),
        "swallowed_whole": (_("Swallowed Whole"), _("Get the window eaten by the Onion Alien.")),
        "pretty_please": (_("Pretty Please"),
                          _("Say the magic word to get the window back from the Onion Alien.")),
        "long_haul": (_("The Long Haul"), _("Add a sound that's an hour long or longer.")),
        "full_album": (_("Full Album"),
                       _("Listen to an hour-long sound all the way to the end.")),
        "wall_of_noise": (_("Wall of Noise"), _("Play 10 sounds at the same time.")),
        "chipmunk": (_("Chipmunk"), _("Turn the pitch all the way up.")),
        "demon_mode": (_("Demon Mode"), _("Turn the pitch all the way down.")),
        "spooky_season": (_("Spooky Season"), _("Play a sound on Halloween.")),
        "ho_ho_honk": (_("Ho Ho Honk"), _("Play a sound on Christmas Day.")),
        "happy_new_noise": (_("Happy New Noise"),
                            _("Play a sound in the first minute of the new year.")),
        "disco_mode": (_("Disco Mode"), _("Switch themes 10 times in 30 seconds.")),
        "hermit": (_("Hermit"), _("Switch on Offline mode while going through Tor.")),
        "pulled_plug": (_("Who Pulled the Plug?"),
                        _("Unplug your mic while Onion Board is open.")),
        "old_school": (_("Old School"), _("Type the Konami code.")),
        "achievement_hunter": (_("Achievement Hunter"), _("Earn 10 secret achievements.")),
        "completionist": (_("Completionist"), _("Earn every other achievement.")),
        "one_hit_wonder": (_("One Hit Wonder"), _("Play one sound 500 times.")),
        "tidy_desk": (_("Tidy Desk"), _("Make 5 tabs for your sounds.")),
        "download_fiend": (_("Download Fiend"), _("Add 100 sounds from links or searches.")),
        "weekend_warrior": (_("Weekend Warrior"), _("Open Onion Board on 10 different weekends.")),
        "on_a_roll": (_("On a Roll"), _("Open Onion Board 7 days in a row.")),
        "unbreakable": (_("Unbreakable"), _("Open Onion Board 30 days in a row.")),
        "speed_run": (_("Speed Run"), _("Play 10 sounds in 10 seconds.")),
        "broken_record": (_("Broken Record"), _("Play the same sound 50 times in one day.")),
        "deep_cut": (_("Deep Cut"), _("Play a sound you haven't played in 30 days.")),
        "clicker": (_("Clicker"), _("Play 1,000 sounds by clicking their pads.")),
        "keyboard_warrior": (_("Keyboard Warrior"), _("Play 1,000 sounds with hotkeys.")),
        "tray_ninja": (_("Tray Ninja"),
                       _("Play 100 sounds with hotkeys while the window is closed.")),
        "phone_home": (_("Phone Home"), _("Play 100 sounds from your phone.")),
        "chat_puppet": (_("Chat Puppet"), _("Let your Twitch chat use 100 commands.")),
        "triggered": (_("Triggered"), _("Have your triggers go off 100 times.")),
        "wait_your_turn": (_("Wait Your Turn"), _("Play a sound that waits in the queue.")),
        "whisper": (_("Whisper"), _("Play 20 sounds at 5% volume or less.")),
        "loop_de_loop": (_("Loop de Loop"), _("Keep a looping sound going for 10 minutes.")),
        "fast_forward": (_("Fast Forward"), _("Turn the speed all the way up.")),
        "slow_mo": (_("Slow Mo"), _("Turn the speed all the way down.")),
        "silence": (_("Silence Is Golden"),
                    _("Keep Onion Board open for an hour without playing a sound.")),
        "blink": (_("Blink and You'll Miss It"), _("Have a sound shorter than 1 second.")),
        "nice": (_("Nice"), _("Have exactly 69 sounds on your board.")),
        "marie_kondo": (_("Marie Kondo"), _("Delete 50 sounds.")),
        "ctrl_z": (_("Ctrl+Z"), _("Bring back 10 deleted sounds.")),
        "name_tag": (_("Name Tag"), _("Rename 25 sounds.")),
        "painter": (_("Painter"), _("Change the colour of 25 pads.")),
        "backup_plan": (_("Backup Plan"), _("Export a backup.")),
        "fresh_start": (_("Fresh Start"), _("Reset your settings.")),
        "bulk_buyer": (_("Bulk Buyer"), _("Add 10 pasted links at once.")),
        "site_seer": (_("Site Seer"), _("Add sounds from 5 different sites.")),
        "search_engine": (_("Search Engine"), _("Search online 100 times.")),
        "deja_vu": (_("Déjà Vu"), _("Try to add a sound that's already on your board.")),
        "not_found": (_("404"), _("Have 5 downloads fail.")),
        "station_loyalist": (_("Station Loyalist"), _("Listen to one radio station for 10 hours.")),
        "seven_seas": (_("Seven Seas"), _("Play radio stations from 6 continents.")),
        "quick_change": (_("Quick Change"), _("Use 10 different voices in one go.")),
        "talk_show": (_("Talk Show"), _("Talk through the voice changer for 3 hours straight.")),
        "lost_in_translation": (_("Lost in Translation"), _("Use live translation for 1 hour.")),
        "petting_zoo": (_("Petting Zoo"), _("Click Bun 100 times.")),
        "owl_pal": (_("Owl Pal"), _("Talk to Hoot 25 times.")),
        "grid_master": (_("Grid Master"), _("Beat Bun at Whack-a-Bun 10 times.")),
        "rock_solid": (_("Rock Solid"), _("Hit 3 home runs in a row off Bun.")),
        "pack_leader": (_("Pack Leader"), _("Share 10 sounds to the Store.")),
        "babel": (_("Babel"), _("Change the app's language 5 times.")),
        "big_picture": (_("Big Picture"), _("Set the interface to its biggest size.")),
        "pocket_size": (_("Pocket Size"), _("Use the mini player for 1 hour.")),
        "zen": (_("Zen"), _("Turn on Lite mode.")),
        "early_bird": (_("Early Bird"), _("Play a sound between 5 and 6 in the morning.")),
        "night_shift": (_("Night Shift"),
                        _("Keep Onion Board open for an hour between 1 and 5 in the morning.")),
        "comeback_kid": (_("Comeback Kid"), _("Open Onion Board after 30 days away.")),
        "leet": (_("Leet"), _("Play a sound at 13:37.")),
        "april_fool": (_("April Fool"), _("Play a sound on 1 April.")),
        "friday_13th": (_("Friday the 13th"), _("Play a sound on a Friday the 13th.")),
        "leap_of_faith": (_("Leap of Faith"), _("Play a sound on 29 February.")),
        "overachiever": (_("Overachiever"), _("Earn 50 achievements.")),
        "high_score": (_("High Score"), _("Reach a score of 3,000.")),
        "autopilot": (_("Autopilot"), _("Turn on Autoplay.")),
        "hands_free": (_("Hands Free"), _("Let Autoplay play 100 sounds.")),
        "set_and_forget": (_("Set and Forget"), _("Keep Autoplay running for 3 hours straight.")),
        "clockwork": (_("Clockwork"), _("Run an Autoplay rule at set times.")),
        "reflexes": (_("Reflexes"),
                     _("Have an Autoplay rule play a sound when something happens.")),
        "silent_treatment": (_("Silent Treatment"),
                             _("Have Autoplay play a sound with its volume at 0%.")),
        "surgeon": (_("Surgeon"), _("Cut a part out of a sound in Edit sound.")),
        "second_thoughts": (_("Second Thoughts"), _("Click a cut-out part to put it back.")),
        "undo_the_undo": (_("Undo the Undo"), _("Put a cut back, then cut it out again.")),
        "frankensound": (_("Frankensound"), _("Combine sounds into a new one.")),
        "mega_mix": (_("Mega Mix"), _("Combine 10 sounds into one.")),
        "russian_doll": (_("Russian Doll"), _("Combine a sound that's already combined.")),
        "point_of_no_return": (_("Point of No Return"), _("Save an edit over the original file.")),
        "pile_up": (_("Pile-up"), _("Turn on Overlap.")),
        "stuck_in_my_head": (_("Stuck in My Head"), _("Let Repeat play a song 10 times over.")),
        "changed_my_mind": (_("Changed My Mind"), _("Stop 100 sounds by pressing them again.")),
        "hush": (_("Hush"), _("Use the Stop all sounds hotkey.")),
        "sneak_peek": (_("Sneak Peek"), _("Preview 25 pads in your headphones.")),
        "try_before_you_buy": (_("Try Before You Buy"), _("Preview a search result, then add it.")),
        "landlord": (_("Landlord"), _("Set a space limit for your sounds.")),
        "moving_day": (_("Moving Day"), _("Move your sounds to another folder.")),
        "over_budget": (_("Over Budget"), _("Go past your sounds' space limit.")),
        "gigabyte_club": (_("Gigabyte Club"), _("Have more than 1 GB of sounds.")),
        "clean_freak": (_("Clean Freak"), _("Talk with Clean mic on for 10 hours.")),
        "before_and_after": (_("Before and After"), _("Use Hear the difference in Mic settings.")),
        "talking_to_myself": (_("Talking to Myself"),
                              _("Hear yourself with a voice on for 10 minutes.")),
        "pitch_perfect": (_("Pitch Perfect"), _("Try all six voices that move your pitch.")),
        "low_battery": (_("Low Battery"), _("Talk as Running out of steam for 10 minutes.")),
        "spin_the_wheel": (_("Spin the Wheel"), _("Talk as Pitch roulette for 30 minutes.")),
        "squeaky_wheel": (_("Squeaky Wheel"), _("Talk as Shouty squeak for 10 minutes.")),
        "clone_wars": (_("Clone Wars"), _("Train an AI voice of your own.")),
        "copycat": (_("Copycat"), _("Make a voice from a clip.")),
        "ventriloquist": (_("Ventriloquist"), _("Have 50 typed lines read in a clip's voice.")),
        "speechwriter": (_("Speechwriter"), _("Have 100 typed lines read out.")),
        "voice_collector": (_("Voice Collector"), _("Download 10 computer voices.")),
        "linguist": (_("Linguist"), _("Download 3 languages.")),
        "universal_translator": (_("Universal Translator"),
                                 _("Speak in English for 1 hour.")),
        "share_the_love": (_("Share the Love"), _("Copy the share code of one of your AI voices.")),
        "imported_goods": (_("Imported Goods"), _("Import a voice model.")),
        "fan_club": (_("Fan Club"), _("Add 10 voices to Favorites.")),
        "direct_line": (_("Direct Line"), _("Set up Straight into my mic.")),
        "testing_testing": (_("Testing, Testing"), _("Press Test on the Setup tab 10 times.")),
        "knob_twiddler": (_("Knob Twiddler"), _("Turn effect knobs 100 times.")),
        "redline": (_("Redline"), _("Push a live control into the red.")),
        "dial_it_in": (_("Dial It In"), _("Turn a Stream Deck+ dial.")),
        "maestro": (_("Maestro"), _("Play a sound from a MIDI controller.")),
        "virtuoso": (_("Virtuoso"), _("Play 500 sounds from a MIDI controller.")),
        "heads_up": (_("Heads Up"), _("Open the overlay 10 times.")),
        "picture_perfect": (_("Picture Perfect"), _("Have 25 sounds with a picture.")),
        "harsh_critic": (_("Harsh Critic"), _("Downvote 10 sounds in Community.")),
        "neighbourhood_watch": (_("Neighbourhood Watch"), _("Report a sound in Community.")),
        "seal_of_approval": (_("Seal of Approval"), _("Have a sound you shared pass review.")),
        "mascot": (_("Mascot"), _("Share a sound with a Bun or Hoot cover.")),
        "spring_cleaning": (_("Spring Cleaning"), _("Use Release RAM.")),
        "under_the_hood": (_("Under the Hood"), _("Open the Resource monitor.")),
        "collectors_edition": (_("Collector's Edition"),
                               _("Still have a limited-edition theme after its season.")),
        "nesting_doll": (_("Nesting Doll"), _("Make a subcategory.")),
        "bubble_trouble": (_("Bubble Trouble"), _("Use the Bubblegum theme.")),
        "hall_of_famer": (_("Hall of Famer"), _("Reach a score of 6,000.")),
        "trophy_cabinet": (_("Trophy Cabinet"), _("Earn 40 secret achievements.")),
    }


@lru_cache(maxsize=128)
def _picture(ach_id: str, size: int, grey: bool) -> QPixmap | None:
    """assets/art/achievement-<id>.png in a circle, greyed while locked, or None."""
    path = art.ART_DIR / f"achievement-{ach_id}.png"
    if not path.is_file():
        return None
    img = QImage(str(path))
    if img.isNull():
        return None
    img = img.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                     Qt.TransformationMode.SmoothTransformation)
    if grey:
        img = img.convertToFormat(QImage.Format.Format_Grayscale8).convertToFormat(
            QImage.Format.Format_ARGB32)
    return QPixmap.fromImage(img)


def _paint_badge(p: QPainter, x: float, y: float, a: ach.Ach, earned: bool, dpr: float):
    """Draw an achievement badge at (x, y) in a BADGE x BADGE box."""
    p.save()
    p.translate(x, y)
    r = QRectF(2, 2, BADGE - 4, BADGE - 4)
    colour = tier_colour(a.tier)
    if a.hidden and not earned:   # a secret: ? in its rarity's ring
        circle = QPainterPath()
        circle.addEllipse(r)
        p.fillPath(circle, QColor(theme.tokens()["card_hi"]))
        g = 22
        p.drawPixmap(int((BADGE - g) / 2), int((BADGE - g) / 2),
                     icons.pixmap("question", g, theme.tokens()["faint"]))
        p.setPen(QPen(colour, 2.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(r)
    elif (pic := _picture(a.id, BADGE - 4, not earned)) is not None:
        circle = QPainterPath()
        circle.addEllipse(r)
        p.setClipPath(circle)
        p.drawPixmap(2, 2, pic)
    else:
        p.drawPixmap(0, 0, badges.badge(a.id, a.tier, BADGE, not earned, dpr))
    p.restore()


class Badge(QWidget):
    """The achievement's badge: Bun in its scene (badges.py), in colour when earned,
    grey and faded while locked; a secret one still locked is a question mark in a ring
    of its rarity's colour. A picture in assets/art (achievement-<id>.png) wins."""

    def __init__(self, a: ach.Ach, parent: QWidget | None = None):
        super().__init__(parent)
        self.a = a
        self.earned = False
        self.setFixedSize(BADGE, BADGE)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        _paint_badge(p, 0, 0, self.a, self.earned, self.devicePixelRatioF())
        p.end()


class _TextSlot:
    """Lightweight text holder for painted Tile lines (keeps .text() / .setText() API)."""
    __slots__ = ("_text",)

    def __init__(self, text: str = ""):
        self._text = text

    def text(self) -> str:
        return self._text

    def setText(self, text: str):
        self._text = text


class _BadgeState:
    """Lightweight badge state for painted Tile (keeps .earned / .update() API)."""
    __slots__ = ("a", "earned", "_owner")

    def __init__(self, a: ach.Ach, owner: Tile):
        self.a = a
        self.earned = False
        self._owner = owner

    def update(self):
        self._owner.update()


class _TextLook(QWidget):
    """Hidden stand-ins for a tile's words: a "section" label and a hint inside an
    "achtile", styled by the app's style sheet like the labels tiles used to hold. Tiles
    paint their words in these fonts and colours (one pair for the page, not three
    labels per tile), so they follow the theme and the font size exactly."""

    def __init__(self, host: QWidget):
        super().__init__(host)
        self.setObjectName("achtile")
        self.hide()
        self.title = QLabel(self)
        self.title.setObjectName("section")
        self.title.setWordWrap(True)
        self.hint = hint_label("")
        self.hint.setParent(self)

    @staticmethod
    def of(host: QWidget) -> tuple[QLabel, QLabel]:
        look = getattr(host, "_text_look", None)
        if look is None or not qt_valid(look):
            look = _TextLook(host)
            host._text_look = look  # pyright: ignore[reportAttributeAccessIssue] - one per grid, kept on it
        look.title.ensurePolished()
        look.hint.ensurePolished()
        return look.title, look.hint


class Tile(QWidget):
    """One achievement: badge, name, what earns it, and its rarity with how far along
    it is or when it was earned; a bar along the bottom while it's on its way.

    Paints its badge and three text lines directly (0 child widgets instead of 4 per
    tile, saving ~524 QWidgets on the Achievements page)."""

    PAD = 12
    GAP = 12
    LINE_GAP = 4
    _WRAP = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
                | Qt.TextFlag.TextWordWrap)

    def __init__(self, a: ach.Ach, name: str, desc: str, parent: QWidget):
        super().__init__(parent)
        self.a, self._name, self._desc = a, name, desc
        self.setObjectName("achtile")
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        # Tab steps through the tiles (a screen reader reads each one's name and state)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.badge = _BadgeState(a, self)
        self.title = _TextSlot()
        self.what = _TextSlot()
        self.status = _TextSlot()
        self.name = ""   # indexed by SettingsDialog search
        self.fraction = 0.0
        self._progress: tuple[float, float, float] | None = None
        self.refresh()

    def _styles(self) -> tuple[QFont, QColor, QFont, QColor]:
        """The title's and hints' fonts and colours, as the style sheet gives them to a
        "section" label and a hint in a tile (_TextLook): every theme, every font size."""
        t, h = _TextLook.of(self.parentWidget() or self)
        return (t.font(), t.palette().color(t.foregroundRole()),
                h.font(), h.palette().color(h.foregroundRole()))

    def _fonts(self) -> tuple[QFont, QFont]:
        tf, _tc, hf, _hc = self._styles()
        return tf, hf

    def _text_heights(self, text_w: int) -> tuple[int, int, int]:
        tf, hf = self._fonts()
        w = max(40, text_w)
        tfm, hfm = QFontMetrics(tf), QFontMetrics(hf)
        th = (tfm.boundingRect(0, 0, w, 1000, self._WRAP, self.title.text()).height()
              + self._title_pad())
        wh = hfm.boundingRect(0, 0, w, 1000, self._WRAP, self.what.text()).height()
        sh = hfm.boundingRect(0, 0, w, 1000, self._WRAP, self.status.text()).height()
        return th, wh, sh

    def _title_pad(self) -> int:
        """The room the style sheet puts above a "section" title (its padding-top): what
        a styled label one line tall needs over its font's line."""
        t, _h = _TextLook.of(self.parentWidget() or self)
        if t.text() != "X":
            t.setText("X")
        return max(0, t.heightForWidth(1000) - QFontMetrics(t.font()).height())

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        text_w = max(40, width - self.PAD * 2 - BADGE - self.GAP)
        th, wh, sh = self._text_heights(text_w)
        body_h = max(BADGE, th + self.LINE_GAP + wh + self.LINE_GAP + sh)
        return body_h + self.PAD * 2

    def sizeHint(self) -> QSize:
        w = max(TILE_W, self.width()) if self.width() > 0 else TILE_W
        return QSize(TILE_W, self.heightForWidth(w))

    def minimumSizeHint(self) -> QSize:
        # the badge and padding, as the labels' layout gave: the grid's rows take the
        # words' height for the width they get (heightForWidth), so a minimum measured
        # at the narrowest width (more lines) left the grid short and squeezed its rows
        return QSize(0, BADGE + self.PAD * 2)

    def refresh(self):
        a = self.a
        when = ach.got(a.id)
        goal = ach.goal(a)
        have = min(ach.value(a.stat), goal)
        progress = (when, goal, have)
        if progress == self._progress:
            return
        self._progress = progress
        earned = bool(when)
        secret = a.hidden and not earned
        self.badge.earned = earned
        self.title.setText("???" if secret else self._name)
        self.what.setText(_("Hidden: keep playing to find it.") if secret
                          else self._desc)
        # the line under is the rarity and what it's worth ("Common · 10 points": never
        # how far along beside it, "Common · 140 of 1,000" read as how many people had
        # it); how far along is the bar, and the numbers or the day it was earned are its
        # tooltip
        locale = QLocale()
        pts = ach.points(a)
        line = f"{tier_name(a.tier)} · " + ngettext("{n} point", "{n} points", pts)
        if earned:
            tip = _("Earned {date}", date=locale.toString(
                QDateTime.fromSecsSinceEpoch(int(when)).date(), QLocale.FormatType.ShortFormat))
        elif secret or goal <= 1:
            tip = ""
        elif a.stat.endswith("_s"):
            tip = _("You're at {have} of {goal} hours",
                    have=locale.toString(have / 3600, "f", 1),
                    goal=locale.toString(int(goal // 3600)))
        else:
            tip = _("You're at {have} of {goal}", have=locale.toString(int(have)),
                    goal=locale.toString(int(goal)))
        self.status.setText(line)
        self.name = f"{self.title.text()} {self.what.text()} {line}"
        self.setToolTip(tip)
        self.fraction = 0.0 if earned or secret or goal <= 1 else have / goal
        self.setAccessibleName(f"{self.title.text()}. {self.what.text()} {line}. {tip}")
        self.updateGeometry()
        self.update()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.update()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.update()

    def paintEvent(self, _e):
        tk = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        shape = QPainterPath()
        shape.addRoundedRect(r, 12, 12)
        p.fillPath(shape, QColor(tk["card_hi"]))
        if self.badge.earned:   # earned: washed and edged in the theme's highlight colour
            live = QColor(tk["live"])
            wash = QColor(live)
            wash.setAlphaF(0.16)
            p.fillPath(shape, wash)
            p.setPen(QPen(live, 1.5))
            p.drawRoundedRect(r.adjusted(0.75, 0.75, -0.75, -0.75), 11.5, 11.5)
        if self.hasFocus():   # the keyboard's ring
            p.setPen(QPen(QColor(tk["accent"]), 2))
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 11, 11)

        # Badge (vertically centred on the left)
        bx = self.PAD
        by = (self.height() - BADGE) / 2
        _paint_badge(p, bx, by, self.a, self.badge.earned, self.devicePixelRatioF())

        # Three text lines (vertically centred to the right of the badge)
        tx = self.PAD + BADGE + self.GAP
        tw = max(1, self.width() - tx - self.PAD)
        tf, tcol, hf, hcol = self._styles()
        th, wh, sh = self._text_heights(tw)
        total_h = th + self.LINE_GAP + wh + self.LINE_GAP + sh
        ty = max(self.PAD, int((self.height() - total_h) / 2))

        p.setFont(tf)
        p.setPen(tcol)
        pad = self._title_pad()
        p.drawText(QRect(tx, ty + pad, tw, th - pad + 2), self._WRAP, self.title.text())
        ty += th + self.LINE_GAP

        p.setFont(hf)
        p.setPen(hcol)
        p.drawText(QRect(tx, ty, tw, wh + 2), self._WRAP, self.what.text())
        ty += wh + self.LINE_GAP
        p.drawText(QRect(tx, ty, tw, sh + 2), self._WRAP, self.status.text())

        if self.fraction > 0:   # how far along: a thin bar in its rarity's colour
            p.setClipPath(shape)
            bar = QRectF(r.left(), r.bottom() - 4, r.width() * self.fraction, 4)
            p.fillRect(bar, tier_colour(self.a.tier))
        p.end()


class TileGrid(QWidget):
    """Tiles in as many equal columns as fit (each at least TILE_W), a row as tall as
    its tallest tile: no ragged rows, no empty strip down the right."""
    GAP = 8

    def __init__(self, parent: QWidget, achievements: list[ach.Ach],
                 words: dict[str, tuple[str, str]], width: int = TILE_W):
        super().__init__(parent)
        self.tiles = [Tile(a, *words[a.id], self) for a in achievements]
        self.shown = set(self.tiles)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(self.GAP)
        # its columns never set its minimum width (three columns' minimum kept a page
        # that jumped narrower, an un-maximise, wider than its window): resizeEvent
        # takes them down to what fits
        self.grid.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.cols = 0
        self._place(self._columns(width))

    def _columns(self, width: int) -> int:
        return max(1, (width + self.GAP) // (TILE_W + self.GAP))

    def _place(self, cols: int, force: bool = False):
        if cols == self.cols and not force:
            return
        self.grid.setEnabled(False)
        try:
            if self.cols:
                for t in self.tiles:
                    self.grid.removeWidget(t)
            for c in range(max(cols, self.cols)):
                self.grid.setColumnStretch(c, 1 if c < cols else 0)
            self.cols = cols
            shown = [t for t in self.tiles if t in self.shown]
            for i, t in enumerate(shown):
                self.grid.addWidget(t, i // cols, i % cols)
        finally:
            self.grid.setEnabled(True)
        self.updateGeometry()

    def show_only(self, tiles) -> int:
        """Show just `tiles` (the filters' picks), closed up; how many there are."""
        picked = set(tiles).intersection(self.tiles)
        if picked != self.shown:
            previous = self.shown
            self.shown = picked
            for t in previous - picked:
                t.hide()
            self._place(self.cols, force=True)
            for t in picked - previous:
                t.show()
        return len(self.shown)

    def minimumSizeHint(self):
        return QSize(TILE_W, self.grid.minimumSize().height())

    def sizeHint(self):
        return QSize(TILE_W, self.grid.sizeHint().height())

    def resizeEvent(self, e):
        w = e.size().width()
        self._place(self._columns(w))
        super().resizeEvent(e)


class _Shown(SettingsPage):
    """Refresh on show and when the visible page gets an unlock."""

    def __init__(self, page: AchievementsPage):
        super().__init__()
        self._page = page

    def showEvent(self, e):
        self._page.refresh()
        super().showEvent(e)

    @Slot(str)
    def unlocked(self, _aid: str):
        if self.isVisible():
            self._page.refresh()
        else:
            # The next search must include the secret's newly revealed name.
            self._page.dlg.mark_stale(("achievements",))


class AchievementsPage(Page):
    def _achievements(self):
        w = _Shown(self)
        # Counting can happen on a worker, and one unlock may earn several more.
        # Read the finished counts on the UI thread after the signal returns.
        self.mw.achievepops.earned.connect(w.unlocked, Qt.ConnectionType.QueuedConnection)
        v = QVBoxLayout(w)
        v.setContentsMargins(sided(w, 0, 0, 16, 12))   # (as SettingsDialog._page's)
        v.setSpacing(12)
        ach.sounds_now(len(self.mw.cfg.sounds))   # (sounds added since the last tick)
        words = texts()
        self.dlg.ach_tiles = []
        self.dlg.ach_cards = []
        v.addWidget(self._filters())
        for hidden, title, hint, icon in (
                (False, _("Achievements"), "", "trophy"),
                (True, _("Secret achievements"),
                 _("Hidden until you find them. The ring says how rare each one is."), "question")):
            score = None
            if not hidden:   # the score so far, at the far end of the first heading
                score = self.dlg.ach_score = QLabel()
                score.setObjectName("achscore")
            card, cv = self._card(title, hint, icon=icon, end=(score,) if score else ())
            v.addWidget(card)
            if not hidden:
                self.dlg.ach_count = hint_label("")
                cv.addWidget(self.dlg.ach_count)
                self._popup_options(w, cv)
            margins = cv.contentsMargins()
            width = self.dlg.tabs.width() - 16 - margins.left() - margins.right()
            grid = TileGrid(card, [a for a in ach.ALL if a.hidden == hidden], words, width)
            self.dlg.ach_tiles += grid.tiles
            cv.addWidget(grid)
            self.dlg.ach_cards.append((card, grid))
        self.dlg.ach_none = hint_label(_("Nothing here yet. Try another filter."))
        self.dlg.ach_none.hide()
        v.addWidget(self.dlg.ach_none)
        v.addStretch(1)
        self._count()
        return w

    def _popup_options(self, page, cv):
        """Whether an earned one pops up at all, and whether that pop-up plays its chime
        (no pop-up, no chime: that box waits greyed until the pop-ups are back on)."""
        mw = self.mw
        alerts, chime = page.option_pair(cv)
        pops = self._option(alerts, _("Show pop-ups"),
                            _("\"Achievement unlocked\" at the bottom of the screen when you "
                              "earn one."),
                            mw.cfg.achievement_popups,
                            lambda b: (mw.set_option("achievement_popups", b),
                                       sound.setEnabled(b)))
        sound = self._option(chime, _("Pop-up sound"),
                             _("Play a chime in your headphones when you earn one."),
                             mw.cfg.achievement_sound,
                             lambda b: mw.set_option("achievement_sound", b))
        sound.setEnabled(mw.cfg.achievement_popups)
        self.dlg.box_ach_popups, self.dlg.box_ach_sound = pops, sound

    # the filters: which ones (all, earned, not yet) and which rarity
    SHOW = ("all", "earned", "todo")

    def _filters(self) -> QWidget:
        from PySide6.QtWidgets import QButtonGroup, QComboBox, QPushButton
        from soundboard.ui.kit.panels.panel import Flow
        from soundboard.ui.kit.wheelguard import no_wheel
        row = QWidget()
        flow = Flow(row, gap=8)
        group = QButtonGroup(row)
        group.setExclusive(True)
        self.dlg.ach_show = {}
        for key, words, icon in zip(self.SHOW, (_("All"), _("Earned"), _("Not yet")),
                                    ("sounds", "check", "clock")):
            b = QPushButton(words)
            b.setObjectName("voicetab")   # (the page-tab chips: checkable, one at a time)
            b.setCheckable(True)
            b.setChecked(key == "all")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            icons.set_icon(b, icon, checked_color="on_accent", size=16)
            b.clicked.connect(self.apply_filters)
            b.clicked.connect(lambda: usage.used("achievements-filter"))
            group.addButton(b)
            flow.addWidget(b)
            self.dlg.ach_show[key] = b
        rarity = QComboBox()
        rarity.setAccessibleName(_("Rarity"))
        rarity.addItem(_("Every rarity"), "")
        for tier in ach.TIERS:
            rarity.addItem(tier_name(tier), tier)
        no_wheel(rarity)
        rarity.currentIndexChanged.connect(self.apply_filters)
        rarity.activated.connect(lambda _i: usage.used("achievements-filter"))
        flow.addWidget(rarity)
        self.dlg.ach_rarity = rarity
        return row

    def apply_filters(self, *_):
        """Show only what the filters pick; a section with none of it goes, and a
        line says so when nothing at all is left."""
        show = next((k for k, b in self.dlg.ach_show.items() if b.isChecked()), "all")
        tier = self.dlg.ach_rarity.currentData() or ""
        left = 0
        # painted once, closed up: a frame of the old, tall card with a few tiles at its
        # bottom showed between
        with settled(self.dlg):
            for card, grid in self.dlg.ach_cards:
                picked = [t for t in grid.tiles
                          if (not tier or t.a.tier == tier)
                          and (show == "all" or (show == "earned") == bool(ach.got(t.a.id)))]
                n = grid.show_only(picked)
                card.setVisible(bool(n))
                left += n
            self.dlg.ach_none.setVisible(not left)

    def _count(self):
        n, total = ach.earned(), len(ach.ALL)
        self.dlg.ach_score.setText(_("Score {score} / {total}",
                                     score=QLocale().toString(ach.score()),
                                     total=QLocale().toString(ach.max_score())))
        self.dlg.ach_score.setAccessibleName(self.dlg.ach_score.text())
        self.dlg.ach_count.setText(_("{n} of {total} earned. The badge's colour is its "
                                     "rarity, like the rare loading screens.", n=n, total=total))

    def refresh(self):
        """Fresh numbers each time the page is shown (they move while the app runs)."""
        from shiboken6 import isValid
        ach.sounds_now(len(self.mw.cfg.sounds))
        earned_changed = False
        for t in getattr(self.dlg, "ach_tiles", ()):
            if isValid(t):
                was_earned = t.badge.earned
                t.refresh()
                if t.badge.earned != was_earned:
                    earned_changed = True
        if isValid(self.dlg.ach_count):
            cfg = self.mw.cfg
            pops, sound = self.dlg.box_ach_popups, self.dlg.box_ach_sound
            with QSignalBlocker(pops), QSignalBlocker(sound):
                pops.setChecked(cfg.achievement_popups)
                sound.setChecked(cfg.achievement_sound)
            sound.setEnabled(cfg.achievement_popups)
            self._count()
            if earned_changed and not self.dlg.ach_show["all"].isChecked():
                self.apply_filters()
