"""The main window: pads, transport, web search, the audio panel."""
from __future__ import annotations

import functools
import logging
import sys
from typing import Any

import numpy as np
from PySide6.QtCore import QEvent, QObject, QRect, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QApplication, QMainWindow, QPushButton,
                               QSystemTrayIcon)
from PySide6.QtWidgets import QMenu  # noqa: F401  (tests swap menus in here)
from shiboken6 import isValid as qt_valid

from soundboard.ui.kit.appearance import theme
from soundboard.online.youtube import ytworker
from engine.playback.engine import Engine, use_output_ids
from engine.playback.engineparts import LITE_BLOCK_S
from soundboard.core.diagnostics import exitwatch
from soundboard.core.runtime import quitclock
from engine.capture import appaudio
from engine.dsp import nativedsp
from engine.playback import nativeengine
from engine.mic import directmic, voicesdk
from soundboard.core.community import achievements
from soundboard.core.startup import autostart
from soundboard.core.userdata import reset, trash
from soundboard.sounds import latesave, library
from engine.dsp import voicefx
from soundboard.control.api import remote
from soundboard.online.tools import ffmpegget
from soundboard.online.network import net, netlog
from engine.mic import profiles
from soundboard.online.network import quality
from soundboard.core.reports import usage
from soundboard.win import shellicon, thumbbar, traycalls
from soundboard.addons import watchaddon
from soundboard.features.apps.replay import InstantReplay
from soundboard.sounds.library import Config, SoundMeta
from soundboard.ui.kit.dialogs.crashdialog import free_dialog
from soundboard.ui.kit.appearance import restyled
from soundboard.ui.kit import slowsave, worker
from soundboard.ui.window.notices.achievepop import AchievementPops
from soundboard.ui.window.ffmpegcontrol import FfmpegControl
from soundboard.ui.window import invitecontrol
from soundboard.ui.window.netcontrol import NetControl
from soundboard.features.sounds.soundscontrol import SoundsControl
from soundboard.features.sounds.library.cachecontrol import CacheControl
from soundboard.ui.window.windowbuild import WindowBuilder
from soundboard.ui.window.appearance.fitcontrol import FitControl
from soundboard.ui.player.transportcontrol import TransportControl
from soundboard.ui.window.tickcontrol import TickControl
from soundboard.ui.window.tickcontrol import TICK_MS
from soundboard.features.sounds.library.searchcontrol import SearchControl
from soundboard.ui.player.playbackcontrol import PlaybackControl
from soundboard.features.setup.appsetupcontrol import AppSetupControl
from soundboard.ui.window.appearance.languagecontrol import LanguageControl
from soundboard.ui.window.notices.tipcontrol import TipControl
from soundboard.ui.window.hotkeycontrol import HotkeyControl
from soundboard.ui.window.aboutcontrol import AboutControl
from soundboard.ui.window.enjoycontrol import EnjoyControl
from soundboard.ui.window.appearance.themecontrol import ThemeControl
from soundboard.features.settings.settingscontrol import SettingsControl
from soundboard.ui.rail.tabinfo import TAB_INDEX
from soundboard.ui.window.tabs.tabcontrol import TabControl
from soundboard.ui.window.notices.statuscontrol import StatusControl
from soundboard.features.routing.miccontrol import MicControl
from soundboard.features.routing.routecontrol import RouteControl
from soundboard.features.routing.devicecontrol import DeviceControl
from soundboard.features.sounds.editor.editcontrol import EditControl
from soundboard.features.sounds.library.lockcontrol import LockControl
from soundboard.features.sounds.sourcecontrol import SourceControl
from soundboard.ui.window.notices.addonnotice import AddonNotice
from soundboard.features.sounds.library.removecontrol import RemoveControl
from soundboard.features.sounds.library.movecontrol import MoveControl
from soundboard.features.sounds.library.padcontrol import PadControl
from soundboard.features.settings.remoteaccess import RemoteAccess
from soundboard.ui.window.buncontrol import BunControl
from soundboard.ui.window.notices.alertcontrol import AlertControl
from soundboard.features.sounds.library.categorycontrol import CategoryControl
from soundboard.features.sounds.imports.importcontrol import ImportControl
from soundboard.ui.window.updatecontrol import UpdateControl
from soundboard.ui.window.hearcheck import HearCheck
from soundboard.ui.window.windowlife import (WindowLife, closing, from_task_manager,
                                               say_after_closing)
from soundboard.ui.window.windowoptions import QUIET_SAVE_MS, SAVE_AGAIN_MS, WindowOptions
from soundboard.ui.window.tabs.windowtabs import WindowTabs
from soundboard.ui.window.notices.windowtoasts import (TOAST_EXPAND, _TONE_SPAN,  # noqa: F401  (moved)
                                              WindowToasts)
from soundboard.ui.kit import a11y, busy
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.kit import reveal as reveal_kit
from soundboard.ui.kit.plaintext import plain_tip
from soundboard.ui.kit import lite
from soundboard.ui.window.appearance import livesize
from soundboard.ui.kit.layout import responsive
from soundboard.ui.rail import sidebar  # noqa: F401  (tests read it here)
from soundboard.sounds.linkids import PLAY_ID as LINK_ID
from soundboard.ui.window import konami, mouseback
from soundboard.features.sounds.library.newsounds import NewSounds
from soundboard.ui.window.spacekey import SpaceKey
from soundboard.ui.window import winwatch
from soundboard.features.sounds.overlays.overlay import Overlay
from soundboard.features.voice.effects import voicefxpanel
from soundboard.ui.kit.widgets import Pad
from soundboard.control.hotkeys.winkeys import Hotkeys
from soundboard.i18n import _

log = logging.getLogger(__name__)


DEFAULT_POLL_MS = 1500   # how often Windows' default output is checked
DISCORD_POLL_MS = 10000  # how often Discord's voice settings are looked at (discordcfg)
RAW_POLL_MS = 2000       # how often the apps recording the mic are counted (rawmic)
TLS_WARM_MS = 2500     # Qt's TLS is set up this long after the start (_warm_tls)
VOICE_POLL_MS = 3000  # how often the game in front is looked at (engine.mic.voicesdk)


class Bridge(QObject):
    loaded = Signal(str, object, str)          # id, data|None, error
    exported = Signal(str, int, str, int)      # file, sounds written, error, left out
    unpacked = Signal(object, object, str)     # backup.Imported|None, backup.Package, error
    worked = Signal(object, object, object)    # _on_worker: then, result|None, error|None
    update = Signal(object, str, bool)         # updates.Release|None, error, asked by the user
    update_progress = Signal(object, object)   # bytes of the new version downloaded, of
                                               # how many (0: not known)
    update_ready = Signal(object, str)         # its installer's Path|None, error
    update_quiet = Signal(bool)   # nobody records the mic: a hidden update can install
    update_started = Signal(object, object, str)  # Release, what start_install raised|None,
                                                  # its traceback
    watch_update = Signal(object)              # a newer Onion Watch: watchaddon.Offer
    addons_update = Signal(object)             # newer add-ons to install: autoupdate.Found
    discord = Signal(object)                   # [discordcfg.Settings] read in the background
    mic_users = Signal(object)                 # [appaudio.App] recording the mic (rawmic)
    counted = Signal(object)                   # a usage count went: what it clears (usage.py)
    imported = Signal(object, object, object)  # meta|None, data|None, Skipped|None
    preview = Signal(str, object, float, int)  # id, audio with unsaved effects|None, gain, gen
    render_progress = Signal(str, int, float)  # id, which render (gen), how far 0..1
    ffmpeg = Signal(object, object)            # ffmpegget.Health, after a fix: "" or its error
    ffmpeg_progress = Signal(int)              # percent of FFmpeg downloaded (-1: not known)
    slept = Signal(str)                        # id: a long sound left asleep (cachecontrol)


START_W, START_H = 1180, 720   # the window's first size, on a screen with room for it
FRAME_ROOM = 48   # the title bar and borders, which the size doesn't count
FRAME_SIDES = 16  # the left and right borders
MIN_VISIBLE_W = 120   # px of a restored window that must sit on a connected screen
MIN_VISIBLE_H = 80
GRAB_BAND_H = 40      # px along the top of the client area (keeps dragging reachable)
GRAB_MIN_H = 20


def start_size(screen) -> tuple[int, int]:
    """START_W x START_H, smaller on a screen without room for it: on a 768 px high
    screen, 720 and the title bar put the bottom strip under the taskbar, and at 125 %
    a 1366 px screen is 1093 wide, so 1180 left the right edge off the screen. (The
    window's fitter folds the bars of a smaller window.)"""
    if screen is None:
        return START_W, START_H
    room = screen.availableGeometry()
    return (max(1, min(START_W, room.width() - FRAME_SIDES)),
            max(1, min(START_H, room.height() - FRAME_ROOM)))


def _clamp_window_to_room(rect: QRect, room: QRect, min_size, title_h: int) -> QRect:
    """Fit `rect` (client coords) inside `room` (availableGeometry), keeping its size when
    it fits and keeping the title bar (`title_h` above `rect.top()`) on screen."""
    max_w = max(min_size.width(), room.width())
    max_h = max(min_size.height(), room.height() - title_h)
    w = min(max(rect.width(), min_size.width()), max_w)
    h = min(max(rect.height(), min_size.height()), max_h)
    top_min = room.top() + title_h
    x = min(max(rect.left(), room.left()), room.right() + 1 - w)
    y = min(max(rect.top(), top_min), room.bottom() + 1 - h)
    return QRect(x, y, w, h)


def _center_on_room(rect: QRect, room: QRect, min_size, title_h: int) -> QRect:
    """Keep `rect`'s size if it fits `room` (minus frame room), centered on `room`."""
    max_w = max(min_size.width(), room.width() - FRAME_SIDES)
    max_h = max(min_size.height(), room.height() - max(FRAME_ROOM, title_h))
    w = min(max(rect.width(), min_size.width()), max_w)
    h = min(max(rect.height(), min_size.height()), max_h)
    x = room.left() + (room.width() - w) // 2
    y = room.top() + max(title_h, (room.height() - h) // 2)
    if y + h > room.bottom() + 1:
        y = max(room.top() + title_h, room.bottom() + 1 - h)
    return QRect(x, y, w, h)


def place_window_rect(bounds, screens, primary, *, maximized: bool = False,
                      min_size=responsive.MIN_SIZE,
                      title_h: int = 0) -> tuple[QRect, Any] | None:
    """Turn saved `window_bounds` (as config.clean_window_bounds leaves them) into
    `(client_rect, target_screen)`, or None to use start_size(). Handles horizontal +
    vertical dual monitors, negative coords, and disconnected or resized monitors while
    leaving a window that already fits untouched."""
    if not bounds:
        return None
    x, y, w, h = bounds["x"], bounds["y"], bounds["w"], bounds["h"]
    if w < min_size.width() or h < min_size.height():
        return None
    title_h = bounds.get("top", title_h)
    rooms = []
    for s in screens or ():
        if s is None:
            continue
        r = s.availableGeometry()
        if not r.isEmpty():
            rooms.append((s, r))
    if not rooms:
        return None
    rect = QRect(x, y, w, h)
    need_w = min(w, MIN_VISIBLE_W)
    need_h = min(h, MIN_VISIBLE_H)
    fallback = (primary if primary is not None and not primary.availableGeometry().isEmpty()
                else rooms[0][0])
    best_s, best_room, best_area = None, None, 0
    for s, r in rooms:
        inter = r.intersected(rect)
        area = max(0, inter.width()) * max(0, inter.height())
        if area > best_area:
            best_s, best_room, best_area = s, r, area
    # A maximized window moved to another monitor (e.g. Win+Shift+Arrow): reopen maximized
    # on that monitor even if normalGeometry() still sits mostly on the previous one.
    max_name = bounds.get("screen", "") if maximized else ""
    if max_name:
        max_entry = next(((s, r) for s, r in rooms if s.name() == max_name), None)
        if max_entry is not None:
            max_s, max_room = max_entry
            if best_s is not max_s:
                return _center_on_room(rect, max_room, min_size, title_h), max_s
    if best_s is None or best_room is None:
        return _center_on_room(rect, fallback.availableGeometry(), min_size, title_h), fallback
    inter = best_room.intersected(rect)
    if inter.width() < need_w or inter.height() < need_h:
        return _center_on_room(rect, fallback.availableGeometry(), min_size, title_h), fallback
    top_band = QRect(rect.left(), rect.top(), w, min(h, GRAB_BAND_H))
    grab_ok = any(
        (ti := r.intersected(top_band)).width() >= need_w
        and ti.height() >= min(top_band.height(), GRAB_MIN_H)
        and rect.top() - title_h >= r.top()
        for _s, r in rooms
    )
    if not grab_ok or w > best_room.width() or h > best_room.height() - title_h:
        return _clamp_window_to_room(rect, best_room, min_size, title_h), best_s
    return rect, best_s


class MainWindow(WindowToasts, WindowTabs, WindowLife, WindowOptions, HearCheck,
                 QMainWindow):
    update_done = Signal(object, str)   # an update check finished: Release|None, error
    update_state = Signal()             # the update card changed (Settings > Updates follows)
    mic_attached = Signal(str, str)     # attach_mic finished: the mic, error ("" = done)
    mic_found = Signal(int, object)     # use_mic: its number, the mic Onion Board is on (str|None)
    mic_probed = Signal(object)         # probe_mic finished: micprobe.Result | None
    helper_checked = Signal()           # michelper.ready() asked again (on a thread)
    cable_removed = Signal(str, str)    # remove_cable finished: why not (cableremove.FAILS,
                                        # "" = done), what to say
    remote_changed = Signal()           # a remote control server started or stopped
    cable_setup_found = Signal(bool)    # VB-Cable's setup program is on this PC (asked on a thread)
    video_found = Signal(str, object)   # a sound's video (Path|None), looked up on a thread
    board_read = Signal(object, str, bool, object)   # import_other read on a thread: Source,
                                        # its board's path ("" = not found), ask, otherboards
                                        # .importable()'s (ok, bad) and entries, or the error
    config_saved = Signal(bool)         # the background save finished: ok
    voice_engine = Signal(object)       # the voice engine of the game in front (a mode key|None)
    default_found = Signal(object)      # Windows' default output, asked on a thread (str|None)
    device_step = Signal(object)        # the device thread's next step for the UI (_off_ui)
    tab_switched = Signal(str, bool)    # Settings > Tabs: a tab (taboff.KEYS) off / on again
    category_programs_changed = Signal()   # a program -> category rule added / removed
    app_setup_changed = Signal()   # an app remembered / forgotten (appsetup)
    bin_filled = Signal(object)    # removed sounds are in the bin: its sound count|None

    # the slim bars across the top of the window (urgent fix, app offer, FFmpeg, language,
    # the survey): one look, ui/kit/topbar.py
    TOP_BARS = ("urgent_bar", "setup_bar", "ff_bar", "addon_bar")

    def __init__(self):
        from soundboard.ui.bun.brand import splash
        from soundboard.ui.window.resources.resourcemonitor import ResourceControl
        from soundboard.online.network import tor
        super().__init__()
        self.netctl = NetControl(self)
        self.soundctl = SoundsControl(self)
        self.cachectl = CacheControl(self)
        self.builder = WindowBuilder(self)
        self.fitctl = FitControl(self)
        self.liveresize = livesize.LiveResize(self)   # an edge dragged: a still picture
        self.transctl = TransportControl(self)
        self.tickctl = TickControl(self)
        self.searchctl = SearchControl(self)
        self.playctl = PlaybackControl(self)
        self.appsetctl = AppSetupControl(self)
        self.langctl = LanguageControl(self)
        self.tipctl = TipControl(self)
        self.addonctl = AddonNotice(self)
        self.hkctl = HotkeyControl(self)
        self.aboutctl = AboutControl(self)
        self.resourcectl = ResourceControl(self)
        self.enjoyctl = EnjoyControl(self)   # *Enjoying Onion Board?* (enjoycontrol.py)
        self.themectl = ThemeControl(self)
        self.setctl = SettingsControl(self)
        self._overlay_editor = None   # its page, while it's open (overlayeditor.py)
        self.tabctl = TabControl(self)
        self.statusctl = StatusControl(self)
        self.micctl = MicControl(self)
        self.routectl = RouteControl(self)
        self.devctl = DeviceControl(self)
        self.lockctl = LockControl(self)
        self.srcctl = SourceControl(self)
        self.editctl = EditControl(self)
        self.rmctl = RemoveControl(self)
        self.movectl = MoveControl(self)
        self.padctl = PadControl(self)
        self.remctl = RemoteAccess(self)
        self.bunctl = BunControl(self)
        self.alertctl = AlertControl(self)
        self.catctl = CategoryControl(self)
        self.impctl = ImportControl(self)
        self.updctl = UpdateControl(self)
        self.newctl = NewSounds(self)
        # shutdown() ran (app.py also calls it on aboutToQuit). Set first: the splash
        # pumps events while the window is built, so its timers can run
        # before the end of __init__
        self._shut_down = False
        self.title = "Onion Board"   # the version is on the rail, under the name
        self.setWindowTitle(self.title)
        self.setAcceptDrops(True)   # files dropped outside the pad grid: see dropEvent
        self.cfg = Config.load()
        library.files.ORGANIZE_BY_SOURCE = self.cfg.organize_by_source
        library.files.OWN_FOLDERS = set(self.cfg.own_folders)
        # left off last time: ON starts from no picked voice, not one from an old run
        self.cfg.voice_fx = voicefxpanel.at_start(self.cfg.voice_fx)
        self.achievepops = AchievementPops(self)   # first: attach() can earn some
        achievements.attach(self.cfg)   # Settings > Achievements counts from here
        achievements.set_goal("rainbow_road", len(theme.THEMES))
        # sounds left on the Undo bar by a crash: into Recently deleted (before the
        # sounds folder is scanned, or their audio joins the board again bare)
        trash.finish_held({m.id for m in self.cfg.sounds})
        if self.cfg.netlog_keep:   # the kept network history: listed, and saved from now
            netlog.keep(library.APP_DIR / netlog.FILE_NAME)
        net.configure_from(self.cfg)   # before anything goes online
        quality.load(self.cfg.data)    # ...and how much it fetches when it does
        tor.configure_from(self.cfg)   # Connection = Tor: starts when something goes online
        tor.qt_status().changed.connect(self.netctl._on_tor)
        self.updctl.check_early()   # GitHub's answer comes while the window is built
        app = QApplication.instance()
        lite.set_on(self.cfg.lite_mode)   # (before anything that animates is built)
        voicefx.set_light(self.light_voice_on())
        directmic.set_helper(self.cfg.mic_helper)   # (before anything asks for admin)
        directmic.remember_worked(self.cfg.mic_worked)
        # before the UI is built, so everything polishes in-theme
        if isinstance(app, QApplication):
            theme.textures_on = self.cfg.theme_texture and not self.cfg.lite_mode
            kept = self.cfg.kept_themes if isinstance(self.cfg.kept_themes, list) else []
            theme.kept = {n for n in kept if isinstance(n, str)}   # (a hand-edited file)
            self.cfg.theme = theme.apply(app, self.cfg.theme, self.cfg.live_color)
            self.themectl.keep_limited(save=False)   # (saved with the next change)
            self.cfg.live_color = theme.live_override
            app.commitDataRequest.connect(self._on_session_end)   # log-off / installer
        self.engine = Engine()
        use_output_ids(self.cfg.output_ids)
        self.engine.device_back = functools.partial(usage.timed, "device-gone")
        self.engine.song_waited = functools.partial(usage.used, "song-waited-for-drive")
        # what changes your mic before it goes out (Clean mic, then the voices): the
        # window's, so Clean mic cleans with the Voice tab switched off too
        self.voice_chain = voicefx.VoiceChain()
        self.engine.voice_chain = self.voice_chain
        self.audio: dict[str, np.ndarray] = {}
        self.pads: dict[str, Pad] = {}
        self._meta: dict[str, SoundMeta] = {}   # id -> meta, rebuilt when the list changes
        self._index()
        self.hotkeys = Hotkeys()
        self.hotkeys.fired.connect(self.hkctl.count_key)
        self.hotkeys.fired.connect(self.hkctl.on_hotkey)
        self.hotkeys.released.connect(self.hkctl.on_hotkey_released)
        self.hotkeys.failed_changed.connect(self.hkctl.on_hotkeys_failed)
        self.hotkeys.broken.connect(self.hkctl.on_hotkeys_broken)
        self.hotkeys.midi.busy_changed.connect(self.hkctl.on_midi_busy)
        self.hotkeys.midi.failed_changed.connect(self.hkctl.on_midi_failed)
        self.replay = InstantReplay(self.cfg.replay_seconds)
        # buttons in the taskbar's hover preview, like Discord's mute / deafen
        tb = thumbbar
        def counted(do):   # a taskbar button pressed (usage.py), then what it does
            return lambda: (usage.used("taskbar-buttons"), do())
        self.thumbbar = tb.ThumbBar(self, {
            tb.LAST: counted(self.playctl.play_last),
            tb.PAUSE: counted(self.playctl._pause_clicked),
            tb.STOP: counted(self.playctl._stop_all_clicked),
            tb.RANDOM: counted(self.playctl.play_random),
            tb.LIVE: counted(lambda: self.set_sending(not self.engine.sending))})
        self._radio_paused = None   # the station Pause stopped, for Play to turn back on
        self.replay.state_changed.connect(self.hkctl.on_replay_state)
        self.overlay = Overlay(self, self.cfg.overlay)
        self._save_failed_shown, self._save_fails = False, 0
        self.bridge = Bridge()
        self.bridge.loaded.connect(self.soundctl.on_loaded)
        self.bridge.loaded.connect(self.editctl._on_loaded)   # after: the pad is ready
        self.bridge.loaded.connect(self.cachectl.on_loaded)
        self.bridge.slept.connect(self.cachectl.on_slept)
        self.bridge.render_progress.connect(self.editctl._on_progress)
        self.bridge.imported.connect(self.impctl.on_imported)
        self.bridge.preview.connect(self.playctl._on_fx_preview)
        self.bridge.exported.connect(self.impctl._on_exported)
        self.bridge.unpacked.connect(self.impctl._on_unpacked)
        self.bridge.worked.connect(self.impctl._on_worked)
        self.bridge.update.connect(self.updctl._on_update)
        self.bridge.update_progress.connect(self.updctl._on_update_progress)
        self.bridge.update_ready.connect(self.updctl._on_update_ready)
        self.bridge.update_quiet.connect(self.updctl._on_quiet)
        self.bridge.update_started.connect(self.updctl._on_update_started)
        self.bridge.watch_update.connect(self.updctl._on_watch_update)
        self.bridge.addons_update.connect(self.updctl._on_addons_update)
        self.bridge.discord.connect(self.alertctl._on_discord)
        self.bridge.mic_users.connect(self.alertctl._on_mic_users)
        self.bridge.counted.connect(self._usage_counted)
        self.ffctl = FfmpegControl(self)
        self.bridge.ffmpeg.connect(self.ffctl.on_answer)
        self.bridge.ffmpeg_progress.connect(self.ffctl.on_progress)
        Pad.single_click = self.cfg.single_click
        Pad.drag_to_reorder = self.cfg.pad_sort == "custom"
        self._quitting = False            # a real quit (not "close to the tray")
        self._lost_clips: list[str] = []   # why a recording couldn't be saved at the quit
        self._session_ending = False      # ...because Windows or an installer asked: no questions
        self._window_bounds_ready = False # start saving bounds once the window has shown
        self._tray_told = False           # the "still running in the tray" note was shown
        self._tray_asked, self._tray_waits, self._tray_ai_names = {}, {}, {}   # (windowlife)
        self._close_ask = None            # the first ✕'s question, while it's open
        self.tray: QSystemTrayIcon | None = None
        self.watch_offer: watchaddon.Offer | None = None   # an urgent Onion Watch fix
        self._discord_timer = QTimer(self, interval=DISCORD_POLL_MS)
        self._discord_timer.timeout.connect(self.alertctl._discord_tick)
        if sys.platform == "win32":
            self._discord_timer.start()
            QTimer.singleShot(3000, self.alertctl._discord_tick)
        self._raw_timer = QTimer(self, interval=RAW_POLL_MS)
        self._raw_timer.timeout.connect(self.alertctl._raw_tick)
        if sys.platform == "win32":
            self._raw_timer.start()
        self.current: str | None = None   # sound shown in the transport bar
        self.start_frac = 0.0             # where ▶ starts if it isn't playing
        self._ui_live = True              # the window is on screen (see _set_tick_rate)
        self.engine.latency = self.cfg.latency if self.cfg.latency in ("low", "high") else "low"
        self.engine.set_block(LITE_BLOCK_S if self.cfg.lite_mode else 0.0)   # (lite.py)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._save_now)
        self._quiet_save = QTimer(self, singleShot=True, interval=QUIET_SAVE_MS)
        self._quiet_save.timeout.connect(self._save_now)
        self._save_again = QTimer(self, singleShot=True, interval=SAVE_AGAIN_MS)
        self._save_again.timeout.connect(self._save_now)   # after one that failed
        # written on a background thread: a slow disk froze the window for seconds
        self._saver = library.Saver(self.cfg, done=self.config_saved.emit)
        self.config_saved.connect(self._on_saved)
        self.bin_filled.connect(self.rmctl._label_bin)

        self._pill_long = ""              # the setup pill's whole text (its tip, its name)
        self._pill_good = False           # set up: the pill hides (_show_pill)
        self._default_out = appaudio.default_output_name()   # see _follow_default_output
        with theme.styled_after(QApplication.instance()):
            self.builder._build_ui()
        restyled.again()   # what measured text, in the theme's fonts now
        from soundboard.features.voice.presets.livesetups import LiveSetups
        self.livesetups = LiveSetups(self)   # My voice combos in the three Live controls
        splash.pump()
        self.devctl._init_devices()
        splash.pump()
        if self.statusctl.setup_state != "ok":
            self.tabs.blockSignals(True)
            self.tabs.setCurrentWidget(self.setup_page)
            self.tabs.blockSignals(False)
            self.rail.sync()   # (it heard nothing)
        if reset.before_update(self.cfg):   # a restore point first, when this is an update
            usage.used("restore-point-update")
        if reset.is_update(self.cfg) and not self.cfg.setup_done:
            # they used an earlier version: an update never opens the setup guide again
            # (What's new comes first; the Setup tab still says what isn't set up)
            self.cfg.setup_done = True
        library.tidy_files(self.cfg)   # files from before library folders move in
        self._rebuild_pads()
        splash.pump()
        self.soundctl._load_all()
        splash.pump()
        self.load_triggers()   # behind the loading screen, not on the tab's first click
        splash.pump()
        self.movectl.start()   # a move left half-way last time carries on
        self.impctl._watch_sounds_folder()
        self.hkctl._fit_overlay_key()
        self.hkctl.register_hotkeys()
        QTimer.singleShot(1500, self.hkctl.ptt_removed_note)   # on the window, once it's up
        # Stream Deck / scripts (Settings → Remote), only if turned on
        def prepare(a, p, go):
            return remote.prepare(self, a, p, go)
        self.remote = remote.RemoteControl(lambda a, p: remote.dispatch(self, a, p), self,
                                           prepare=prepare)
        # ...and from the user's other devices, over their own Tailscale (its own switch)
        self.remote_away = remote.RemoteControl(lambda a, p: remote.dispatch(self, a, p), self,
                                                away=True, phone=False,
                                                name="control API over Tailscale",
                                                prepare=prepare)
        self.remctl.apply_remote()
        self.remctl.remote_addons = self.remctl._load_remote_addons()
        # Settings → Remote's Connect Twitch: listens only once the streamer has connected
        from soundboard.control.api.twitchlink import TwitchLink
        self.twitch = TwitchLink(self)
        self.twitch.apply()
        self.remctl._pocket_card()   # its card on Setup (if it's installed) and its tab
        a11y.label_tree(self, force=True)   # names for the icon-only buttons

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tickctl.tick)
        self.timer.start(TICK_MS)
        app = QApplication.instance()
        assert isinstance(app, QApplication)   # made before the window
        app.applicationStateChanged.connect(self.tickctl._set_tick_rate)
        app.applicationStateChanged.connect(self.micctl._app_state)
        # Space plays / pauses on the Sounds and Radio tabs, wherever the focus is
        self._space = SpaceKey(self, self.playctl._space_action)
        self._konami = konami.KonamiCode(self, lambda: konami.react(self))
        # the mouse's back side button presses the page's Back, as in a browser
        self._mouse_back = mouseback.MouseBack(self)
        # which voice chat the game you're playing uses: a hint by Who's listening
        self.voice_suggestion: str | None = None
        self.voice_why = ""   # why it's suggested, for the hint ("Discord is listening…")
        self.voice_hints: list[profiles.Hint] = []   # everything seen, for the simple modes
        self.mode_why = ""    # why the simple mode picked the shaping it uses
        self.listeners = voicesdk.Listeners() if sys.platform == "win32" else None
        self.voice_watch = voicesdk.Watcher() if sys.platform == "win32" else None
        self._voice_timer = QTimer(self)
        self._voice_timer.timeout.connect(self.appsetctl._voice_tick)
        if self.voice_watch is not None:
            self._voice_timer.start(VOICE_POLL_MS)
        self.addonctl.start()   # an add-on install the app closed in the middle of
        self.enjoyctl.start()   # *Enjoying Onion Board?*, when it's due (enjoy.py)
        self.catctl._update_cat_timer()   # program -> category rules (catswitch.py)
        # the headphones follow Windows' default output when it changes
        self._default_timer = QTimer(self)
        self._default_timer.timeout.connect(self.devctl._default_tick)
        self._default_timer.timeout.connect(self.devctl._recover_devices)
        self._default_timer.timeout.connect(self.devctl._cable_mic_tick)
        self._default_timer.timeout.connect(self.devctl._inputs_tick)   # a mic plugged in
        self.default_found.connect(self.devctl._on_default_found)
        self.device_step.connect(lambda step: step())
        self.devctl.open_late()
        if sys.platform == "win32":
            self._default_timer.start(DEFAULT_POLL_MS)
        self.fitctl._init_fit()
        self.resourcectl.schedule()
        self._restore_window_bounds()
        self._init_tray()
        if autostart.available():
            autostart.refresh(self.cfg.autostart_hidden)   # the app may have moved
        self._pending_note: str | None = None
        if self.cfg.load_note:   # settings came from a backup or the defaults: say so
            QTimer.singleShot(1200, self._show_load_note)
        usage.audio_dlls()
        if nativeengine.failed() or nativedsp.LIB is None:   # an audio DLL didn't load
            QTimer.singleShot(1500, self, self._tell_engine_failed)
        QTimer.singleShot(TLS_WARM_MS, self, self._warm_tls)
        QTimer.singleShot(TLS_WARM_MS, self, self._precompile_addons)

    def _precompile_addons(self):
        """The add-ons' compiled files (modules.precompile), written on a thread while
        nothing plays, so opening the Triggers tab doesn't skip a sound. Once per
        add-on version: after that it only checks they're there."""
        from soundboard.addons import modules
        engine = self.engine
        worker.run(lambda: modules.precompile(modules.discover(), engine.any_playing),
                   name="addon-precompile")

    def _warm_tls(self, tries: int = 0):
        """Qt sets up its TLS (reads Windows' certificates) on the first https request,
        which can stall on Windows' certificate store. Warm it up on a background thread
        soon after startup while nothing plays (no network: nothing is sent)."""
        if self._shut_down:
            return
        if self.engine.any_playing() and tries < 20:
            QTimer.singleShot(TLS_WARM_MS, self, lambda: self._warm_tls(tries + 1))
            return

        def _warm():
            try:
                from PySide6.QtNetwork import QSslConfiguration
                QSslConfiguration.defaultConfiguration()
            except Exception:  # noqa: BLE001 - a later request sets it up as before
                log.debug("warming up TLS failed", exc_info=True)

        worker.run(_warm, name="warm-tls")

    _show_bun = False       # the set-up running is the first one: Bun's show explains it

    def _show_load_note(self):
        """Started hidden in the tray (--tray at sign-in)? Then the box waits for the
        window to be opened, instead of popping up over whatever the user is doing."""
        if self.isVisible():
            self._tell_load_note(self.cfg.load_note)
        else:
            self._pending_note = self.cfg.load_note

    def _tell_load_note(self, note: str):
        """Settings lost or taken from a backup: a card that stays until it's closed (a
        timed one was gone before anyone read it), with the settings folder a click away."""
        self.tell(_("Settings were restored"), note, "warn", 0, key="load-note",
                  action=(_("Open folder"),
                          lambda: busy.open_folder(library.CONFIG_PATH.parent, window=self)))

    def _tell_engine_failed(self):
        """One of the app's audio DLLs didn't load: one card, that stays until it's closed.
        Blocked by Windows, a new copy is blocked too: it says what doesn't work (once a
        version, when that's only adding effects to sounds). Missing or damaged: Repair."""
        from soundboard import __version__
        no_sound = nativeengine.failed() is not None
        if nativedsp.blocked(nativeengine.FAULT if no_sound else nativedsp.FAULT):
            if no_sound:
                text = _("Your sounds can't play because of that. Reinstalling doesn't "
                         "change it.")
            elif self.cfg.blocked_told == __version__:
                return
            else:
                text = _("Your sounds, mic and voices still work, but you can't add effects "
                         "to a sound. Reinstalling doesn't change it.")
                self.cfg.blocked_told = __version__
                self._save_later()
            self.tell(_("Windows blocked a part of Onion Board"), text, "warn", 0,
                      key="engine-failed")
            return
        if self.updctl.repair_stuck:   # it was tried, and the installer changed nothing
            title = _("The repair didn't finish")
            text = _("Another program may be using Onion Board's files. Restart your PC, then "
                     "press Repair again.")
        else:
            title = _("One of Onion Board's files is missing or damaged")
            text = _("Repair downloads Onion Board again and puts the file back. Your sounds "
                     "and settings stay.")
        self.tell(title, text, "warn", 0, key="engine-failed",
                  action=(_("Repair"), self.updctl.repair))

    # ------------------------------------------------------------------ UI build
    def _on_download_started(self, url: str, title: str, kind: str, secs: float = 0.0):
        pm = self.ytresults.thumb_for(url)
        channel, card_secs = self.ytresults.meta_for(url)
        self.download_bar.set_active(url, title, kind, pm, channel, secs or card_secs)
        self.mini_download_bar.set_active(url, title, kind, pm, channel, secs or card_secs)

    def _added_sound(self, url: str) -> str | None:
        """The pad a download was added as, while it's still a sound (the download
        card's ▶ and Show)."""
        sid = self.linkbar.added_ids.get(url)
        return sid if sid and self.meta(sid) is not None else None

    def _show_sound(self, sid: str, ring: bool = False):
        """The download card's Show: the Sounds tab, the pad picked and scrolled to.
        `ring`: a yellow ring pulses round it too."""
        self.tabs.setCurrentIndex(TAB_INDEX["sounds"])
        self.playctl.select(sid)

        def reveal():   # once the tab has laid its pads out
            pad = self.pads.get(sid)
            if pad is None:
                return
            area = self._pads_scroll
            if ring and (inner := area.widget()) is not None:   # in the middle, not at an edge
                mid = pad.mapTo(inner, pad.rect().center()).y()
                area.verticalScrollBar().setValue(mid - area.viewport().height() // 2)
                reveal_kit.ring(pad)
            else:
                area.ensureWidgetVisible(pad)
        QTimer.singleShot(0, self._pads_scroll, reveal)

    def _show_existing(self, fp: str):
        """An Add refused as already in the library: that sound's pad, ringed. The
        category showing switches when it isn't in it (to All, or the sound's own
        category when it's hidden from All)."""
        m = next((m for m in self.cfg.sounds if m.fingerprint == fp), None)
        if m is None:
            return
        cfg = self.cfg
        if not library.in_view(m.tags, cfg.category, cfg.subcategory, cfg.hidden_from_all):
            if library.in_view(m.tags, cfg.category, "", cfg.hidden_from_all):
                self.catctl.set_subcategory("")
            elif library.in_view(m.tags, "", "", cfg.hidden_from_all):
                self.catctl.set_category("")
            else:
                self.catctl.set_category(library.split_tag(m.tags[0])[0])
        self._show_sound(m.id, ring=True)

    def _mini_setup(self):
        room = fit.screen_room(self) if QApplication.primaryScreen() else None
        w, h = max(800, self.width()), max(600, self.height())
        if room is not None:   # never past a small screen (1366 x 768 at 125 %: 566 high)
            w, h = min(w, room.width() - FRAME_SIDES), min(h, room.height() - FRAME_ROOM)
        self.resize(max(w, self.width()), max(h, self.height()))
        self.tabs.setCurrentWidget(self.setup_page)
        self.fitctl._refit()

    def _sync_mini_mic(self):
        if not hasattr(self, "mini_mic"):
            return
        on = self.cfg.mic_enabled
        with QSignalBlocker(self.mini_mic), QSignalBlocker(self.chk_mic):
            self.mini_mic.setChecked(on)
            self.chk_mic.setChecked(on)
        # the state in words and a struck-through mic when muted (as voice apps show it),
        # so "Mic on" reads as how it is, not as what a click does
        self.mini_mic.setText(_("Mic on") if on else _("Mic muted"))
        icons.set_icon(self.mini_mic, "mic" if on else "mic_off", None, "on_accent", size=16)
        self.mini_mic.setAccessibleName(_("My mic"))   # a toggle: "checked" says the state
        self.mini_mic.setAccessibleDescription(self.mini_mic.text())
        if hasattr(self, "mic_lbl"):   # the bottom strip says it the same way
            rename = getattr(getattr(self, "mic_presets", None), "rename", None)
            if rename is not None:   # its own name, or Mic muted (TitleRename.instead)
                rename.show_name()
                title = self.mic_lbl.property("full_text")
            else:
                title = _("My mic") if on else _("Mic muted")
                self.mic_lbl.setText(title)   # (steady_text: the same width, no refit)
            icons.set_label_icon(self.mic_icon, "mic" if on else "mic_off", "muted")
            tab = self._deck_tabs[0]
            tab.setToolTip(title)
            tab.setAccessibleName(title)
            icons.set_icon(tab, "mic" if on else "mic_off", "muted")

    def _set_np_name(self, text: str):
        self._name_seek.set_text(text)   # (cut to its room, with "…")
        self.np_name.setToolTip(plain_tip(text))   # a sound's name: web / board text
        self.mini_name.setText(text)   # hides itself when it has no room
        for p in self.editctl.players():
            p.set_name(text, self.np_name.toolTip())
        if text == _("Pick a sound"):   # nothing picked: no time either
            self._set_np_time("")

    def _set_np_time(self, text: str):
        """The player's time. Blank (nothing picked) it hides, so the seek line runs
        all the way to the buttons instead of stopping at an empty gap."""
        self.np_time.setText(text)
        self.mini_time.setText(text)
        for p in self.editctl.players():
            p.set_time(text)
        self._show_np_time()

    def _show_np_time(self, tight: bool | None = None):
        if tight is not None:
            self._np_time_tight = tight   # the fitter's say: no room for it
        show = bool(self.np_time.text()) and not getattr(self, "_np_time_tight", False)
        if show == self.np_time.isHidden():
            self.np_time.setVisible(show)
            responsive.touch(self.np_time)
            if tight is None:   # came or went by itself: the row needs fitting, or the
                self.fitctl._refit()   # name was squeezed to nothing until the next fit

    def _focus_deck(self, i: int):
        """An icon in the narrow levels strip clicked: its group is the one shown."""
        self._mixer_focus = i
        if self._deck_tabs[i].hasFocus():   # it just hid: keep the keyboard in the strip
            self._deck_tabs[i - 1 if i else 1].setFocus()
        self.fitctl._fit.reset()   # the groups aren't the same width: fit again
        self.fitctl._refit()

    # ------------------------------------------------------------------ devices
    RESCAN_SHOWN_S = 3.0   # a Re-scan button shows what it found this long

    _direct_shown: Any = None


    DIRECT_GRACE_S = 4.0   # the board's own mic open this long, and still no sign of it
    SETTLE_S = 20.0        # after setting it up: how long Windows gets to load it
    SETTLE_MORE_S = 25.0   # ...and once more, if it isn't working when that runs out
    MIC_SILENT_S = 20.0    # no sound from the mic this long, and none before: the card says so

    _backdrop: Any = None

    def setup_backdrop(self):
        """The very first launch: a plain backdrop over the window until the guide is
        done (nothing behind the guide but the theme and the logo). Put up before the
        window first shows (app.py), so the app never flashes up before the guide."""
        if self._backdrop is None and not self.cfg.use_mode:
            from soundboard.features.setup.wizard.setupbackdrop import Backdrop
            self._backdrop = Backdrop(self)
        return self._backdrop

    def run_setup(self, resumed: bool = False, install_cable: bool = False):
        """The quick-setup guide (first launch, or the Setup tab's Step-by-step guide).
        `resumed`: reopened by itself after the restart the virtual cable needed.
        `install_cable`: opened on the cable step, installing it (quietly, with its
        checklist)."""
        from soundboard.features.setup.wizard.setupbackdrop import Backdrop
        from soundboard.features.setup.wizard.setupwizard import SetupWizard
        backdrop = self.setup_backdrop()
        if backdrop is None:   # opened again: the guide's a card in the window, so the
            backdrop = Backdrop(self, logo=False)   # board behind it goes plain too
        backdrop.settle()   # its logo fades as the guide comes in
        wiz = SetupWizard(self, resumed=resumed, install_cable=install_cable)
        wiz.exec()
        free_dialog(wiz)
        self._backdrop = None
        backdrop.reveal()
        self.routectl._prepare_all()
        # the installer's "from Soundpad" box waits for this, so its progress card
        # isn't stuck over the guide (a no-op once it's done)
        QTimer.singleShot(300, self.impctl.import_queued)
        QTimer.singleShot(2000, self.impctl.tidy_free_packs)
        QTimer.singleShot(500, lambda: invitecontrol.welcome(self))   # "{name} invited you"


    # the Sounds tab's quick hotkeys menu: Config's name for each, and its icon there
    QUICK_HOTKEYS = {"stop_hotkey": "stop_all", "stop_sounds_hotkey": "stop",
                     "pause_hotkey": "pause", "skip_hotkey": "next",
                     "random_hotkey": "shuffle", "last_hotkey": "history",
                     "mic_hotkey": "mic", "clean_hotkey": "wave",
                     "hotkeys_off_hotkey": "live_off",
                     "overlay_hotkey": "gamepad"}

    # ------------------------------------------------------------------ FFmpeg
    # (ui/window/ffmpegcontrol.py: the check, getting it, and its bar)
    @property
    def ffmpeg(self) -> ffmpegget.Health | None:
        """The last FFmpeg check's answer."""
        return self.ffctl.health

    def check_ffmpeg(self):
        self.ffctl.check()

    def fix_ffmpeg_clicked(self, btn: QPushButton, force: bool = False):
        self.ffctl.fix_clicked(btn, force)

    # ------------------------------------------------------------------ language
    # ------------------------------------------------------------------ tips
    # Settings pages showing state from outside the config (downloads, add-ons, Tor,
    # updates, the remote's add-ons) or the order the tabs are in: refreshed in a kept
    # Settings when shown again
    SETTINGS_LIVE_PAGES = ("data", "connection", "help", "updates", "remote", "about",
                           "achievements", "tabs")
    # config that changes without Settings showing it (counts, tips, the tab shown, the
    # Voice tab's speech, what you pick and drag about on the tabs and in the levels strip)
    # or that it keeps up to date itself (app_setup_changed). A change to the rest builds a
    # new Settings on the next click (6x an open that keeps it): tests/ui/test_tab_hop_work.py
    # checks a whole Settings reads none of these, but for the ones named there.
    SETTINGS_PRINT_SKIP = ("sounds", "tab", "category", "tip_day", "tips_seen",
                           "update_checked", "whats_new_seen", "load_note",
                           "speech",
                           "app_setup", "settings_advanced", "edit_advanced",
                           "achievements",   # (its tiles refresh on show and before search)
                           "voice_fx", "voice_clip_height",
                           "voice_clips_expanded", "discord_talk",
                           "sound_vol", "sound_vol_name", "mic_vol", "mic_vol_name", "mon_vol",
                           "monitor_sounds",
                           "pad_width", "pad_sort", "pad_view", "list_rows",
                           "subcategory", "subcategories",
                           "app_view", "app_card_width", "app_clip_group", "app_clip_height",
                           "app_clips_expanded", "apps_paths", "apps_hidden", "apps_categories",
                           "sidebar_open", "sidebar_order", "window_maximized", "window_bounds",
                           "screen", "store_seen")

    CUES = {"start": (660, 990), "stop": (990, 660), "saved": (880, 880, 1320), "fail": (330, 247)}

    # ------------------------------------------------------------------ sounds
    def _index(self):
        """Rebuild the id -> meta lookup (call after any change to cfg.sounds)."""
        self._meta = {m.id: m for m in self.cfg.sounds}

    def meta(self, sid) -> SoundMeta | None:
        if sid == LINK_ID:
            return self.searchctl._link_meta
        return self._meta.get(sid)

    def gain_for(self, m: SoundMeta, volume=None) -> float:
        v = m.volume if volume is None else volume
        return v * (m.level_gain if self.cfg.level_volumes else 1.0)

    def _pad_relay(self):
        """What every pad's clicks, keys and menu reach the window through."""
        r = getattr(self, "_pad_signals", None)
        if r is None:
            from soundboard.ui.kit.pad import PadSignals   # (here: the imports are busy)
            r = self._pad_signals = PadSignals(self)
            r.activated.connect(self.playctl.clicked)
            r.space.connect(self.playctl.space_pad)
            r.chosen.connect(self.playctl.select)
            r.pick.connect(self.selection.on_pick)
            r.step.connect(self.grid.focus_step)
            r.menu.connect(self.padctl.pad_menu)
            r.nudge.connect(self.padctl.nudge_volume)
            r.rename.connect(self.soundctl.rename_sound)
            r.edit.connect(self.editctl.edit)
            r.stop_render.connect(self.editctl.stop_render)
            r.seen.connect(self.newctl.seen)
        return r

    def _rebuild_pads(self):
        """Sync the pad widgets with cfg.sounds: keep the ones that still exist, create
        the new ones, drop the removed ones."""
        self._index()
        if getattr(self, "triggers", None) is not None:   # not built yet on the first call
            self.triggers.sounds_changed()
        board_changed = getattr(getattr(self, "voice", None), "board_changed", None)
        if board_changed is not None:   # the Voice tab's Background card's board sounds
            board_changed()
        keep = {m.id for m in self.cfg.sounds}
        for sid in [s for s in self.pads if s not in keep]:
            p = self.pads.pop(sid)
            p.setParent(None)
            p.deleteLater()
        ordered = []
        for m in library.sorted_sounds(self.cfg.sounds, self.cfg.pad_sort):
            p = self.pads.get(m.id)
            if p is None:
                p = Pad(m, self.cfg.pad_width)
                p.relay = self._pad_relay()   # (wired once for every pad, not per pad)
                self.pads[m.id] = p
                r = self.editctl.rendering(m.id)
                if r is not None:   # (a new pad for a sound whose effects are rendering)
                    p.state, p.render_frac, p.can_stop = "rendering", r.frac, r.old_fx is not None
            p.state = "ready" if self.cachectl.playable(m.id) else p.state
            p.saving = self.lockctl.locked(m.id)
            p.selected = m.id == self.current
            ordered.append(p)
        self.hkctl.numbers.renumber([p.meta.id for p in ordered])
        self.newctl.pads_rebuilt()   # (sounds not seen before glow)
        self.grid.set_pads(ordered, layout=False)   # laid out once, by the filter next
        self.searchctl.apply_filter(self.search.text())
        self.statusctl._update_status()

    # ------------------------------------------------------------------ search, rename
    # ------------------------------------------------------------------ loading sounds
    # ------------------------------------------------------------------ order and view
    def _focus_sounds_page(self, _i: int):
        """Switched to Sounds with the focus left behind on another tab (a hidden clip
        editor): the page takes it, so its Ctrl+V works straight away. Not from the tab
        rail: going down it with the arrow keys, the focus stays there."""
        page = self.sounds_page
        fw = QApplication.focusWidget()
        if (own := self.focusWidget()) is not None and self.rail.isAncestorOf(own):
            return
        if self.tabs.currentWidget() is page and (fw is None or not page.isAncestorOf(fw)):
            page.setFocus(Qt.FocusReason.OtherFocusReason)

    # ------------------------------------------------------------------ tick
    # The window's visibility sets the UI timer's pace: 24/s for the meters and
    # visualisers while it's on screen, even behind another program, TICK_IDLE_MS while it's
    # hidden in the tray or minimised (nothing to paint, but the stream
    # watchdog must go on). Qt tells us through these three
    # events and applicationStateChanged.
    def showEvent(self, ev):
        shellicon.on_show(self)   # the Jump List icon, before the taskbar button exists
        shellicon.paint_background(self, theme.T["bg"])
        shellicon.cloak_until_drawn(self)   # back from the tray: never a white window first
        winwatch.watch(self).attach()   # Space and the drop veil, on the QWindow as it is now
        super().showEvent(ev)
        self._window_bounds_ready = True
        if not getattr(self, "_start_focus_set", False):
            # (again here: start-up can still switch the tab after __init__, to Setup)
            self._start_focus_set = True
            self.tabctl._focus_open_tab()
        self.tickctl._set_tick_rate()
        note, self._pending_note = getattr(self, "_pending_note", None), None
        if note:   # held back while the window was in the tray (see __init__)
            QTimer.singleShot(400, lambda: self._tell_load_note(note))
        later, self.updctl._whats_new_later = getattr(self.updctl, "_whats_new_later", None), None
        if later is not None:   # held back while the window was in the tray
            QTimer.singleShot(700, lambda: self.updctl.whats_new(later))

    def nativeEvent(self, event_type, message):
        # every Windows message passes here: keep it a few attribute reads. The handle
        # can exist before __init__ has made the taskbar buttons
        tb = getattr(self, "thumbbar", None)
        if tb is not None and tb.native_event(message):
            return True, 0
        live = getattr(self, "liveresize", None)
        if live is not None:
            if live.sizing(message):
                return True, 1   # (a size held back while the edge is dragged)
            if drag := livesize.drag_edge(message):   # the edge held / let go
                live.drag(drag > 0)
        about = getattr(self, "aboutctl", None)
        if about is not None:
            about.sizes.swap.coming(message)   # (maximise, restore, snap: in one step)
        if closing(message) and not getattr(self, "_shut_down", True) and from_task_manager():
            self.end_now()   # (before Qt sees it: an open dialog would turn it away)
            return True, 0
        return super().nativeEvent(event_type, message)

    def hideEvent(self, ev):
        super().hideEvent(ev)
        self.tickctl._set_tick_rate()

    def changeEvent(self, ev):
        super().changeEvent(ev)
        if ev.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            fitctl = getattr(self, "fitctl", None)
            if fitctl is not None:
                fitctl.window_activated()
        if ev.type() == QEvent.Type.WindowStateChange:
            self.tickctl._set_tick_rate()
            if self.isVisible() and not self.isMinimized():   # (minimised keeps what it was)
                was_max = self.cfg.window_maximized
                self.cfg.window_maximized = self.isMaximized()
                self._remember_window_bounds(changed=self.cfg.window_maximized != was_max)

    def _window_frame_top(self) -> int:
        """Height of the title bar above the client area, in logical px."""
        return max(0, self.geometry().top() - self.frameGeometry().top())

    def _restore_window_bounds(self) -> None:
        """Restore the saved normal size/position (or maximized state on its monitor)."""
        primary = QApplication.primaryScreen()
        target = place_window_rect(self.cfg.window_bounds, QGuiApplication.screens(), primary,
                                   maximized=self.cfg.window_maximized)
        if target is not None:
            # Only its place, before Windows makes the window: made first (create(), then
            # setScreen()), it kept the main screen's title bar and borders, and on a screen
            # with another scaling it opened 2 px wider at every start
            rect, _screen = target
            self.setGeometry(rect)
        else:
            self.resize(*start_size(primary))
        if self.cfg.window_maximized:   # shows maximised, as it was when it closed
            self.setWindowState(Qt.WindowState.WindowMaximized)

    def _remember_window_bounds(self, *, save: bool | None = False, changed: bool = False) -> None:
        """Save the window's normal client bounds (and screen while maximized)."""
        if (not getattr(self, "_window_bounds_ready", False)
                or getattr(self, "_shut_down", False)
                or not self.isVisible()
                or self.isMinimized()
                or self.isFullScreen()):
            return
        old = self.cfg.window_bounds if isinstance(self.cfg.window_bounds, dict) else {}
        min_w, min_h = responsive.MIN_SIZE.width(), responsive.MIN_SIZE.height()
        if self.isMaximized():
            g = self.normalGeometry()
            if g.isValid() and g.width() >= min_w and g.height() >= min_h:
                new: dict[str, int | str] = {
                    "x": int(g.x()), "y": int(g.y()),
                    "w": int(g.width()), "h": int(g.height()),
                }
                old_top = old.get("top")
                top = (old_top if isinstance(old_top, int) and not isinstance(old_top, bool)
                       and old_top > 0 else self._window_frame_top())
                if top > 0:
                    new["top"] = int(top)
            elif old:
                new = {k: v for k, v in old.items() if k != "screen"}
            else:
                return
            screen = fit.screen_of(self)
            if screen is not None and screen.name():
                new["screen"] = screen.name()
        else:
            g = self.geometry()
            if not g.isValid() or g.width() < min_w or g.height() < min_h:
                return
            new = {"x": int(g.x()), "y": int(g.y()), "w": int(g.width()), "h": int(g.height())}
            top = self._window_frame_top()
            if top > 0:
                new["top"] = int(top)
        if new != old:
            self.cfg.window_bounds = new
            changed = True
        if changed and save is not None:
            self._save_later() if save else self._save_quietly()

    def moveEvent(self, ev):
        super().moveEvent(ev)
        self._remember_window_bounds()

    # ------------------------------------------------------------------ small windows
    def _show_pill(self):
        """The setup pill: only while something needs fixing."""
        self.pill.setVisible(not self._pill_good)
        self.pill.setProperty("outputgood", self._pill_good)
        if hasattr(self, "rail"):
            self.rail.refresh_output()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        live = getattr(self, "liveresize", None)
        if live is not None and live.resized():
            return   # the edge is being dragged: laid out once it rests or is let go
        if hasattr(self.fitctl, "_fit"):
            self.fitctl.jumped(ev.oldSize(), ev.size())
            # right away, before the frame is painted: a queued refit let each frame
            # paint twice, before and after, which made parts of the window flash
            self.fitctl._refit()
        self._remember_window_bounds()

    # Files dropped anywhere else on the window (the toolbar, another tab, the edge of
    # the pad area) are added just like ones dropped on the pads.
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if files:
            e.acceptProposedAction()
            # after the drop returns, so Explorer isn't frozen until a dialog is answered
            QTimer.singleShot(0, lambda: self.impctl.import_files(files))

    def closeEvent(self, ev):
        hiding = (self.tray is not None and traycalls.shown(self.tray) and self.cfg.tray
                  and not self._quitting)
        if hiding and self._ask_how_to_close():
            ev.ignore()   # its answer closes the window again
            return
        if (not hiding and not self._shut_down and self.linkbar.downloading()
                and not modalframe.confirm(
                    self, _("Download running"),
                    _("A download is still running. If you close now, it's lost. "
                      "Close anyway?"), _("Close anyway"), danger=True)):
            ev.ignore()
            self._quitting = False
            return
        if (not hiding and not self._shut_down and not self._session_ending
                and not self._ok_to_quit_unsaved()):
            ev.ignore()
            self._quitting = False
            self._save_again.start()   # (keeps trying)
            return
        if self.tray is not None and traycalls.shown(self.tray) and self.cfg.tray \
                and not self._quitting:
            ev.ignore()   # keep running in the tray: hotkeys, overlay and sounds go on
            self._remember_window_bounds(save=True)
            self.hide()
            if not self._tray_told:
                self._tray_told = True

                def _tell_tray():   # (next turn: the tray may be gone or hidden by then)
                    tray = self.tray
                    if (tray is not None and qt_valid(tray) and tray.isVisible()
                            and not self._shut_down):
                        traycalls.say(
                            tray, _("Onion Board is still running"),
                            _("Your hotkeys keep working. Right-click this icon to quit."),
                            ms=5000)
                QTimer.singleShot(0, self, _tell_tray)
            return
        if self.tray is not None:
            traycalls.hide_to_quit(self.tray)
            QTimer.singleShot(0, QApplication.quit)
        self.shutdown()
        super().closeEvent(ev)

    def end_now(self):
        """Task Manager's End task. It asks the window to close first, and an app still
        there half a second later counts as hung: Windows stops it to write a report and
        its tray icon stays for up to minutes. So no tray and no question: save, and end
        here, not after the event loops of any open dialogs."""
        log.info("closed from Task Manager")
        exitwatch.task_manager()   # (the reason for a hang Windows logs from here on)
        quitclock.hurry()
        self._quitting = True
        if self.tray is not None:
            # (Windows leaves the icon of an app that just ends)
            traycalls.hide_to_quit(self.tray)
        self.shutdown()
        from soundboard.core import app
        app.end_process(0)

    def _finish_clips(self):
        """A recording still being saved gets in before the app ends (its tab may be off
        by now). The window is hidden already, so one that takes a moment shows Bun's
        loading card saying so, drawn on its own thread; one that fails says why."""
        from soundboard.ui.bun.brand import splash

        def say():
            splash.show()
            splash.set_status(_("Saving the clip…"))
        try:   # (End task leaves no time to look at anything)
            self._lost_clips = slowsave.finish(None if quitclock.hurried() else say)
        finally:
            splash.close()

    def shutdown(self):
        """Everything a real quit must do, once: from closeEvent, or from aboutToQuit
        when Windows ends the session while the window is hidden in the tray. Each
        step runs even if an earlier one failed, so settings are always saved."""
        from soundboard.online.network import tor
        if self._shut_down:
            return
        self._remember_window_bounds(save=None)
        self._shut_down = True
        # the steps below block the window by design (some wait a little each, and
        # exitwatch.quitting writes to disk): stop hangwatch first so a slow quit
        # isn't saved as a never-ended freeze (exitwatch covers a quit that never ends)
        hangwatch = getattr(QApplication.instance(), "hangwatch", None)
        if hangwatch is not None:
            hangwatch.stop()
        exitwatch.quitting()   # a run that dies from here on died closing (exitwatch.py)
        exitwatch.quitting_step("MainWindow.hide")
        self.hide()
        if self.bunctl.bun_mode is not None:   # (cfg.bun["on"] stays: it starts as Bun next time)
            self.bunctl.bun_mode.close()
        steps = (self.movectl.shut_down,   # first: a move stops where it is
                 self.editctl.finish_swaps,   # (the settings saved have the new file)
                 self.rmctl._finish_removals, self.rmctl._bin_at_quit, self.timer.stop,
                 self.resourcectl.stop,
                 self._voice_timer.stop, self.devctl._default_poll.stop,
                 self.alertctl._discord_poll.stop, self.alertctl._raw_poll.stop,
                 self.micctl.sonar_poll.stop,
                 self.alertctl.start_discord_quit,   # (discord_quit, below)
                 self.ffctl.closing, self._remember_usage, self._count_at_quit,
                 self.cfg.save,
                 self._send_count_at_quit,
                 self.hkctl.numbers.shutdown, self.overlay.shutdown,
                 self.achievepops.shutdown,
                 self.hotkeys.stop, self.replay.stop, self.remote.stop,
                 self.remctl.stop_away, self.twitch.quit,
                 self.remctl._stop_remote_addons,
                 self._finish_count_at_quit,   # sent meanwhile; before Tor stops
                 self.radio.shutdown, tor.shutdown, self.apps.shutdown,
                 self.triggers.shutdown, self.store.shutdown,
                 self.linkbar.shutdown, ytworker.drop_all,
                 self.livesetups.shutdown,
                 self.voice.shutdown, self._shut_engine, shellicon.detach,
                 self.thumbbar.close, self._finish_clips,
                 self.alertctl.discord_quit,   # (it had all of the above to get there)
                 latesave.flush,   # a list Windows wouldn't let it save till now
                 netlog.flush,   # what's still open, once the rest closed
                 self._mark_stopped)   # last: this run ended cleanly (usage.py)
        with quitclock.running():   # one limit for all their polite waits together
            for step in steps:
                step_name = _shutdown_step_name(step)
                exitwatch.quitting_step(step_name)
                try:
                    step()
                except Exception:  # noqa: BLE001 - keep shutting the rest down
                    log.exception("shutdown step %s failed", step_name)
        if self._lost_clips and not self._session_ending and not quitclock.hurried():
            say_after_closing(_("Couldn't save clip") + "\n\n" + self._lost_clips[0])
        e = self.engine
        rings = e.ring_counts()
        log.info("closed cleanly (drop-outs %s, callback errors %s, stalls %d, "
                 "radio gaps %d / skips %d, mic into cable gaps %d / skips %d)",
                 e.xruns, e.cb_errors, e.stalls, *rings["radio"], *rings["mic"])


def _shutdown_step_name(step) -> str:
    """Short safe name for a MainWindow.shutdown step, e.g. `tor.shutdown` or
    `Engine.shutdown`, for logs and exitwatch."""
    name = getattr(step, "__name__", "")
    owner = getattr(step, "__self__", None)
    if owner is not None:
        prefix = type(owner).__name__
    else:
        mod = getattr(step, "__module__", "")
        prefix = mod.rsplit(".", 1)[-1] if mod else ""
    return f"{prefix}.{name}" if prefix and name else (name or "step")
