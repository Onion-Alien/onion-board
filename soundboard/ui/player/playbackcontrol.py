"""Playing sounds in the main window: a pad played (or queued, or waiting its turn), Up next
and its chips, Space, select, play / pause, stop one or all, skip, seek, play the last
one again, a random sound, the headphones-only cue beep, and the effects preview.

MainWindow makes one ``PlaybackControl`` (``MainWindow.playctl``); everything here runs on
the UI thread."""
from __future__ import annotations

import html
import logging
import time
from typing import TYPE_CHECKING, Any

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton
from shiboken6 import isValid as qt_valid

from soundboard.ui.kit.panels.panellayouts import CHIPS_GAP
from soundboard.sounds import library
from soundboard.sounds.decode import stream
from engine.dsp import soundfx
from soundboard.ui.kit.appearance import theme
from soundboard.core.community import achievements
from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage
from engine.playback.engine import JOIN_AHEAD_S, SR
from soundboard.i18n import _
from soundboard.sounds.library import PRESS_MODE, lined, load_original
from soundboard.speech.realtime.live import TTS_SID
from engine.playback.shuffle import ShuffleBag
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit import worker
from soundboard.ui.rail import sidebar
from soundboard.ui.window.controller import Controller
from soundboard.sounds.linkids import PLAY_ID as LINK_ID
from soundboard.features.sounds.livedock import CHIP_LEAST_W, CHIP_NAME_W, PILL_PAD, TEXT_PAD
from soundboard.ui.player.upnext import NAMES, UpNextPopup, Waiting
from soundboard.ui.kit.widgets import fmt_pos

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

# an effects preview of a sound longer than this renders only its first PREVIEW_S
# (soundfx.preview_part): a 2-hour song's pitch shift took minutes to start playing
PREVIEW_WHOLE_S = 5 * 60
PREVIEW_S = 30
# an effects preview of a sound up to this long renders in memory, nothing written:
# each one wrote its whole render to the disk, though most previews are never saved
# (and one this short is quick to render again when it is)
PREVIEW_MEM_S = 60
CHIPS_ROW_H = 30      # the now-playing row: a chip's 24 px ■ button, its margins and border
WANTED_S = 10.0       # a sound pressed while it loads still plays once loaded within this


def _nothing():
    """Space with nothing to play (PlaybackControl._space_action)."""


class PlaybackControl(Controller):
    """Playing sounds for one MainWindow (``mw``)."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        # play counts and Ctrl+wheel volumes: saved within a few seconds, not on each press
        # (a spammed hotkey wrote the whole config every time); closing saves the rest
        self._count_save = QTimer(mw, singleShot=True, interval=5000)
        self._count_save.timeout.connect(mw._save_now)
        self.shuffle = ShuffleBag()       # the random-sound hotkeys
        self._last_sid: str | None = None   # the last sound played (its replay hotkey)
        self.repeat = False   # the player's Repeat: one song loops until it's stopped
        self._repeat_sid: str | None = None   # ...which one (None: the next one started)
        self._repeat_seen = False   # ...and it has played since (stopped: the next one loops)
        self._queue: list[str] = []       # sounds waiting for the ones playing to finish
        self._stopped_at = (0.0, "")       # (when, which) a ■ for one sound last stopped
        self._cool: dict[str, float] = {}   # sid -> time.monotonic() its cooldown ends
        self._waiting: dict[str, list[QTimer]] = {}   # sid -> its delayed starts
        self._wanted: dict[str, float] = {}   # sid -> when it was pressed while still loading
        self._wanted_now: dict[str, bool] = {}   # ... and whether that was play(now=True)
        self._asked: set[str] = set()   # pressed, and its press still has to hear how it went
        self._wanted_seek: set[str] = set()   # ... by ▶ after a drag on the seek bar
        self._pad_preview: str | None = None
        self._preview_wait = 0.0
        self._preview_gen = 0            # newest effects preview (older renders are dropped)
        self._preview_done = None         # its done(ok) callback while it renders
        # what each sound's preview plays: (its effects, the share of the whole it starts
        # at and the share it covers: a long sound's is only its first part)
        self.preview_of: dict[str, tuple[dict, float, float]] = {}
        self._preview_info: tuple | None = None   # (gen, preview_of entry, start) of a render
        self._seeking = False
        self._chip_groups: tuple = ()   # the Now playing row's, for a new Edit sound player
        self._next_key: tuple | None = None   # what Up next shows (_update_up_next)
        self._wide_chip: QFrame | None = None   # the row's first chip: its whole name if it fits
        self._zero_vol_said = False   # the "Sounds volume is at 0%" toast, once per time
        self._muted_said = False      # the "you're muted" one, once per mute

    def press_mode(self, m) -> str:
        """How a press of pad `m` plays (engine.play's mode): its own On press, with
        the player's Overlap on a Solo sound only restarts itself, the others play on.
        A Toggle one stops the others too when it starts, unless that Overlap is on."""
        mode: str = PRESS_MODE.get(m.mode) or m.mode
        if self.mw.cfg.overlap_sounds:
            return "restart" if mode == "solo" else mode
        return "toggle-solo" if mode == "toggle" else mode

    def _takes_over(self, sid: str, m) -> bool:
        """Does playing `sid` now stop the other sounds? (Not a Toggle sound's second
        press: that only stops itself.)"""
        mode = self.press_mode(m)
        return mode == "solo" or (mode == "toggle-solo"
                                  and self.mw.engine.state(sid) is None)

    def press(self, sid: str):
        """You pressed a sound (its pad, hotkey, overlay tile, Stream Deck or phone key):
        it plays, or with Settings' *Press a sound again to stop it* on, a Solo one that
        plays (or is about to) stops. The other modes were picked for that sound, so they
        keep their own way. play() is for what isn't a press: the queue, Replay, triggers."""
        m = self.mw.meta(sid)
        if (m is not None and self.mw.cfg.press_again_stops
                and PRESS_MODE.get(m.mode, m.mode) == "solo" and self._on_or_coming(sid)):
            self._cancel_waiting(sid)
            self._stop_sound(sid)
            self.mw.tickctl._wake()
            achievements.bump("press_stop")
            return
        self.play(sid)

    def _on_or_coming(self, sid: str) -> bool:
        """Is `sid` playing (or paused), in its wait before playing, or pressed while it's
        still being read in?"""
        return (self.mw.engine.state(sid) is not None or sid in self._waiting
                or (sid in self._wanted
                    and time.monotonic() - self._wanted[sid] < WANTED_S))

    def in_the_way(self, sid: str) -> bool:
        """Does a playing `sid` hold up the queue (and make way for Play all / ⏭)? A
        board sound does; a looping one is a background and never ends, so it doesn't."""
        m = self.mw._meta.get(sid)
        return m is not None and not m.loop

    def set_overlap(self, on: bool):
        """The player's Overlap button: every Solo sound plays over the others."""
        mw = self.mw
        if on != mw.cfg.overlap_sounds:
            mw.set_option("overlap_sounds", on)
            if on:
                usage.used("overlap-sounds")
        b = getattr(mw, "btn_overlap", None)
        if b is not None and b.isChecked() != on:
            b.setChecked(on)

    def play(self, sid, now: bool = False, after: tuple[str, float] | None = None):
        """Play a pad's sound as its settings say (by default one at a time: a new
        sound stops the others, PRESS_MODE): its cooldown, a Queue sound waiting
        for the ones playing, its wait before playing. now=True skips all of that (the
        queue and a delayed start, whose press was already checked). `after`: it fades in
        from that song (engine.play)."""
        mw = self.mw
        m = mw.meta(sid)
        data = mw.audio.get(sid)
        log.debug("play pressed: %s now=%s known=%s loaded=%s", sid, now, m is not None,
                  data is not None)
        if m is None or mw.lockctl.refuse(sid):
            return
        if not now and data is not None:
            t = time.monotonic()
            if t < self._cool.get(sid, 0.0):
                return   # in its cooldown: a spammed key does nothing
            if m.cooldown:
                self._cool[sid] = t + m.delay + m.cooldown
            if m.mode == "queue":
                self.repeat_makes_way()
            if m.mode == "queue" and (self._pads_playing() or self.starting() or self._queue):
                self.queue_sound(sid)
                return
            if m.delay > 0:
                timer = QTimer(mw)
                timer.setSingleShot(True)
                timer.timeout.connect(lambda s=sid, tm=timer: self._waited(s, tm))
                self._waiting.setdefault(sid, []).append(timer)
                timer.start(int(m.delay * 1000))
                self.select(sid)
                return
        if data is None:   # say why nothing happens instead of silently ignoring the press
            p = mw.pads.get(sid)
            if (PRESS_MODE.get(m.mode, m.mode) == "toggle" and sid in self._wanted
                    and time.monotonic() - self._wanted[sid] < WANTED_S):
                self._drop_wanted(sid)   # a toggle pad's second press: it stays off
                return
            if p is not None and p.state == "rendering" and mw.editctl.rendering(sid):
                mw.toast(_("“{name}” can't play until its effects are applied ({how})",
                           name=html.escape(m.name), how=mw.editctl.render_words(sid)),
                         "warn", key="render-wait")
            elif mw.cachectl.wake(sid):   # a long one asleep, or one that couldn't be
                self._wanted[sid] = time.monotonic()   # loaded: read in, then it plays
                self._wanted_now[sid] = now
                self._asked.add(sid)
            else:   # it plays once it's loaded (loaded()), as a press a moment later would
                self._wanted[sid] = time.monotonic()
                self._wanted_now[sid] = now
                self._asked.add(sid)
                mw.toast(_("“{name}” is still loading…", name=html.escape(m.name)), "warn")
            return
        if sid != LINK_ID and LINK_ID in mw.engine.playing() and not after and (
                (self._takes_over(sid, m) and not m.loop)
                or mw.searchctl._pad_for_link(mw.searchctl._link_url) == sid):
            # a sound that stops the others stops the web search's song too (the
            # engine leaves that voice alone): it played over it, two songs at once.
            # Its own pad (the song saved) starts it again from the top instead.
            # Play over it is the pad's Overlap mode; a loop is a background.
            self._stop_sound(LINK_ID)
        live = getattr(mw, "livesetups", None)
        if live is not None:   # a Live controls setup's AI voice: its version of the sound
            data = live.for_play(sid, data)
            if data is None:
                self.select(sid)
                return   # being made in the AI voice first: it plays when it's ready
        if self.repeat and not m.loop and self._takes_over(sid, m):
            # it replaces Repeat's song: that one loops, and the engine's Solo leaves a
            # loop playing (a background), so it's stopped here or both songs play on
            if self._repeat_sid != sid:
                self.repeat_makes_way()
            self._repeat_sid = None   # it's the one that loops now
        self.select(sid)
        self._last_sid = sid
        mw.cachectl.used(sid)
        v = mw.engine.play(sid, data, mw.gain_for(m), mon_gain=mw.gain_for(m, m.headphone_volume),
                             loop=m.loop or self.repeats(sid, start=True),
                             mode=self.press_mode(m),
                             fade_in=0.0 if lined(m) else m.fade_in, fade_out=m.fade_out,
                             line=m.volume_line or None,
                             only=("main", "obs") if m.only_them else None, after=after)
        mw.tickctl._wake()
        if v is not None and after:
            self.said_fade(after)
        if v is not None and sid != LINK_ID:   # (a toggle pad's stop isn't a play)
            if run := getattr(mw.autoplay, "run", None):
                run.pressed(sid)
            m.plays += 1   # Most played
            achievements.played(sid=sid, plays=m.plays, gain=m.volume * mw.cfg.sound_vol)
            if not self._count_save.isActive():
                self._count_save.start()
        if v is not None:   # an open Edit sound window shows what plays now
            mw.editctl.follow(sid)
        if v is not None and sid != LINK_ID:   # Wall of Noise
            achievements.at_once(sum(1 for s in mw.engine.playing() if s in mw._meta))
        if v is not None:   # a new install's first steps (usage.py; once each, if counted)
            usage.step(mw.cfg, "played-sound")
            if mw.routectl._main_name() is not None:   # (a new user's route is the mic
                usage.step(mw.cfg, "sent-to-others")   # before anything is set up on it)
        if v is None and not mw.engine.active_outputs():
            mw.say(_("<span style='color:{status}'>No audio device is open, pick "
                       "one in Setup.</span>", status=theme.status('warn')), "warn")
        self._say_zero_volume(v is not None)
        self._say_muted(v is not None, m.name)

    def _say_muted(self, played: bool, name: str):
        """A sound started while muted (Live off): a hotkey or the control API plays it
        in your own headphones only, with nothing on screen saying why nobody else hears
        it. Said once, until you go live again (sending_changed)."""
        mw = self.mw
        if (not played or mw.engine.sending or self._muted_said or mw.cfg.route == "off"
                or mw.routectl._main_name() is None):
            return
        self._muted_said = True
        usage.used("muted-note")
        mw.toast(_("You're muted, so only you hear “{name}”.", name=html.escape(name)),
                 "warn", 8000, key="muted-play",
                 action=(_("Go live"), lambda: (usage.used("muted-go-live"),
                                                mw.set_sending(True))))

    def sending_changed(self, on: bool):
        if on:
            self._muted_said = False   # muted again later: say it again
            self.mw.unsay("muted-play")

    def _say_zero_volume(self, played: bool):
        """A sound started with the Sounds volume at 0%: it still plays in your own
        headphones, so it seems to work while nobody else hears it. Said once, until
        the volume goes up again (sound_volume_changed)."""
        mw = self.mw
        if not played or mw.cfg.sound_vol > 0:
            return
        if mw.cfg.route == "off":   # nobody else hears it anyway: no warning, but the
            achievements.event("sound-vol-0")   # badge (Silent But Deadly) still counts
            return
        if self._zero_vol_said:
            return
        self._zero_vol_said = True
        usage.used("sound-vol-0")
        mw.toast(_("Your Sounds volume is at 0%, so nobody else hears your sounds."), "warn",
                 8000, key="sound-vol-0",
                 action=(_("Set to 100%"), lambda: (usage.used("sound-vol-0-fixed"),
                                                     mw.vol_sound.spin.setValue(100))))

    def sound_volume_changed(self, v: float):
        if v > 0:
            self._zero_vol_said = False   # back at 0 later: say it again
            self.mw.unsay("sound-vol-0")

    def _waited(self, sid: str, timer: QTimer):
        """A sound's wait before playing is over."""
        timers = self._waiting.get(sid, [])
        if timer in timers:
            timers.remove(timer)
            if not timers:
                del self._waiting[sid]
            self.play(sid, now=True)
        timer.deleteLater()

    def _cancel_waiting(self, sid: str):
        for timer in self._waiting.pop(sid, []):
            timer.stop()
            timer.deleteLater()

    def _pads_playing(self) -> bool:
        """Is one of the board's sounds playing (not a preview, cue or the radio)?"""
        mw = self.mw
        return any(self.in_the_way(sid) and not paused
                   for sid, (_p, paused) in mw.engine.playing().items())

    def starting(self) -> bool:
        """Is a board sound about to start: pressed (or next in the queue) while it's
        still being read in, e.g. a long one asleep (~0.5-2 s)? The queue waits for it
        as it waits for a sound playing, or the next one starts too and cuts it off."""
        mw = self.mw
        loading = mw.soundctl._loading
        t = time.monotonic()
        return any(sid in loading and sid in mw._meta and t - w < WANTED_S
                   for sid, w in self._wanted.items())

    def set_repeat(self, on: bool):
        """The player's Repeat (the loop button by the speed): the player's song, if it's
        playing (or else the next one started), goes on looping until it's stopped, with
        no restart. Another sound started over it plays once as ever; a song that
        replaces it (or the next one started, once it's stopped) loops in its place:
        Repeat stays on until its button turns it off. Off: it ends at its end.
        A web search's song loops too. A pad set to loop keeps looping either way."""
        mw = self.mw
        if on == self.repeat:
            return self._show_repeat()
        was, self.repeat = self._repeat_sid, on
        playing = mw.engine.playing()
        target = mw.current if on and mw.current in playing else None
        self._repeat_sid, self._repeat_seen = target, False
        sid = target if on else was   # the song it starts or stops looping now
        if sid is not None and sid in playing:
            m, data = mw.meta(sid), mw.audio.get(sid)
            if m is not None and data is not None and not m.loop:
                mw.engine.swap(sid, data, loop=on)
        if on:
            usage.used("live-repeat")
        self._show_repeat()

    def repeats(self, sid: str, start: bool = False) -> bool:
        """Does Repeat loop `sid`? `start`: it's starting now, so with Repeat on and no
        song picked yet, it's the one."""
        if not self.repeat:
            return False
        if start and self._repeat_sid is None:
            self._repeat_sid = sid
        return sid == self._repeat_sid

    def repeat_makes_way(self):
        """A new pick (a Queue pad, Play next, a web search's Play) that would wait for
        the songs playing: Repeat's song loops until it's stopped, so it would wait for
        ever, the old song looping on and the new one stuck in Up next. It stops, as a
        solo press stops it, and the new one loops in its place."""
        sid = self._repeat_sid
        if not self.repeat or sid is None or sid not in self.mw.engine.playing():
            return
        m = self.mw.meta(sid)
        if m is not None and m.loop and sid != LINK_ID:
            return   # a pad set to loop: a background, it never holds anything up
        self._stop_sound(sid)
        self._repeat_sid, self._repeat_seen = None, False

    def _repeat_tick(self, playing):
        """Repeat's song stopped, or another took its place: Repeat stays on and the
        next song started loops (only its button turns it off)."""
        sid = self._repeat_sid
        if not self.repeat or sid is None:
            return
        if sid in playing:
            self._repeat_seen = True
            self._count_loop(sid, playing[sid][0])
        elif self._repeat_seen:
            self._repeat_sid, self._repeat_seen = None, False

    def _count_loop(self, sid: str, pos: float):
        """Repeat's song went from its end back to its start: one more time round
        (Stuck in My Head counts the most rounds of one song)."""
        was_sid, was_pos, rounds = getattr(self, "_loop_seen", (None, 0.0, 0))
        if sid != was_sid:
            rounds = 0
        elif was_pos >= 0.8 and pos <= 0.2:
            rounds += 1
            achievements.at_least("repeat_loops", rounds)
        self._loop_seen = (sid, pos, rounds)

    def _show_repeat(self):
        b = getattr(self.mw, "btn_repeat", None)
        if b is not None and b.isChecked() != self.repeat:
            b.blockSignals(True)
            b.setChecked(self.repeat)
            b.blockSignals(False)

    def _board_song_playing(self, playing=None) -> bool:
        """Is one of the board's sounds playing or paused? A web search's Play waits
        for it (Up next), as a pad's Play next does. A looping one (rain, a hum) is a
        background: that would never end, so a song doesn't wait for it."""
        mw = self.mw
        playing = mw.engine.playing() if playing is None else playing
        return any(sid in mw._meta and not mw._meta[sid].loop for sid in playing)

    def clicked(self, sid: str):
        """A pad clicked (or Enter on it): played as its settings say."""
        achievements.played_by("click")
        self.press(sid)

    def queue_sound(self, sid: str) -> bool:
        """Play `sid` once the board's sounds playing now have finished (now, if none are:
        True then)."""
        mw = self.mw
        if mw.lockctl.refuse(sid):
            return False
        achievements.at_least("queued", 1)   # (Wait Your Turn)
        self.repeat_makes_way()
        if (not self._pads_playing() and not self.starting() and not self._queue
                and not mw.linkbar.up_next() and LINK_ID not in mw.engine.playing()):
            self.play(sid, now=True)
            return True
        self._queue.append(sid)
        self._say_queue()
        return False

    def queue_category(self, name: str, shuffled: bool):
        """Play every sound in category `name`, one after another."""
        mw = self.mw
        sids = [m.id for m in mw.cfg.sounds if name in m.tags and mw.cachectl.playable(m.id)]
        if not sids:
            self.cue("fail")
            mw.toast(_("No sounds in “{name}” to play yet", name=html.escape(name)), "warn")
            return
        if shuffled:
            self.shuffle.rng.shuffle(sids)
        self._queue = sids
        for sid in mw.engine.playing():   # the board's sounds make way (not the radio
            if self.in_the_way(sid):        # or a looping background)
                mw.engine.stop(sid)
        self._next_in_queue()

    def fade_time(self, old: str, new: str, data=None) -> float:
        """Seconds `old` fades into `new` for if `new` starts now; 0: not now, or not at
        all (the setting is off). Near `old`'s end it has `new` read in, if it's asleep.
        `data`: `new`'s audio, when it's a web search's song."""
        mw = self.mw
        want = mw.cfg.song_fade
        if want <= 0:
            return 0.0
        left = mw.engine.time_left(old)
        if left is None or left > want + JOIN_AHEAD_S:
            return 0.0
        if data is None:
            data = mw.audio.get(new)
            if data is None:
                if new in mw.cachectl.sleeping:
                    mw.cachectl.wake(new)
                return 0.0
            live = getattr(mw, "livesetups", None)
            if left <= want and live is not None and not live.has(new):
                return 0.0   # (its AI voice version is made once its turn comes)
        return mw.engine.fade_into(old, want, data)

    def said_fade(self, after: tuple[str, float]):
        usage.used("song-fade")
        log.info("fading into the next song over %.1f s", after[1])

    def fade_into_next(self, playing) -> bool:
        """The song Up next waits for is nearly over: its next one starts now, faded in.
        False: not now (it starts once that one has ended, as ever)."""
        mw = self.mw
        if mw.cfg.song_fade <= 0 or self.starting():
            return False
        queue, links = self._queue, mw.linkbar.up_next()
        if not queue and not links:
            return False
        waits = [s for s in playing if s == LINK_ID or self.in_the_way(s)]
        if len(waits) != 1:   # (several at once: it waits for the last of them)
            return False
        old = waits[0]
        if queue:
            new = next((s for s in queue
                        if mw.meta(s) is not None and mw.cachectl.playable(s)), None)
            if new is None or not (secs := self.fade_time(old, new)):
                return False
            self._next_in_queue((old, secs))
            return True
        secs = self.fade_time(old, LINK_ID, mw.linkbar.next_audio())
        if secs and mw.linkbar.play_next(after=(old, secs)):
            self.said_fade((old, secs))
            return True
        return False

    def _next_in_queue(self, after: tuple[str, float] | None = None):
        mw = self.mw
        while self._queue:
            sid = self._queue.pop(0)
            if mw.meta(sid) is not None and mw.cachectl.playable(sid):
                self.play(sid, now=True, after=after)
                self._say_queue()
                return

    def _say_queue(self):
        """What's up next, said in a message where the row over the player isn't on screen
        (the mini player, Settings): there it says so all the time."""
        mw = self.mw
        if self._queue and not mw._up_next_chip.on_screen():
            m = mw.meta(self._queue[0])
            name, n = html.escape(m.name if m else "?"), len(self._queue) - 1
            self._queue_said = (
                _("Up next: “{name}” (+{n} more) · Stop all clears the queue", name=name, n=n)
                if n else _("Up next: “{name}” · Stop all clears the queue", name=name))
            mw.toast(self._queue_said, key="queue")
        elif getattr(self, "_queue_said", None):   # ran out / cleared / the row says it
            self._queue_said = None
            mw.unsay("queue")

    def select(self, sid):
        mw = self.mw
        if mw.current != sid:
            if mw.current in mw.pads:
                mw.pads[mw.current].selected = False
                mw.pads[mw.current].update()
            mw.current = sid
            mw.start_frac = 0.0
            if sid in mw.pads:
                mw.pads[sid].selected = True
                mw.pads[sid].update()
            m = mw.meta(sid)
            mw._set_np_name(m.name if m else "")

    def deselect(self):
        """Nothing in the player: Space and ▶ have no sound to play until a pad is
        picked again."""
        mw = self.mw
        if mw.current in mw.pads:
            mw.pads[mw.current].selected = False
            mw.pads[mw.current].update()
        mw.current = None
        mw.start_frac = 0.0
        mw._set_np_name(_("Pick a sound"))
        mw.np_name.setToolTip(_("Select a sound pad to use these playback controls."))

    def toggle_play_pause(self):
        mw = self.mw
        sid = mw.current
        if not sid:
            return
        st = mw.engine.state(sid)
        if st:
            mw.engine.set_paused(sid, not st[1])
            mw.tickctl._wake()
            return
        if mw.lockctl.refuse(sid):
            return
        pad = mw.searchctl._pad_for_link(mw.searchctl._link_url) if sid == LINK_ID else None
        if pad is not None:
            # a web search's song that ended, and Add put it on the board too: ▶ plays
            # the sound (its loop, trim, volume), not the download that has none of them
            frac = mw.start_frac
            mw.searchctl._drop_link()
            self.select(pad)
            mw.start_frac, sid = frac, pad
            if self._repeat_sid == LINK_ID:
                self._repeat_sid = pad
        m, data = mw.meta(sid), mw.audio.get(sid)
        if m and data is not None:
            frac = 0.0 if mw.start_frac >= 0.995 else mw.start_frac
            mw.engine.play(sid, data, mw.gain_for(m), mon_gain=mw.gain_for(m, m.headphone_volume),
                           loop=m.loop or self.repeats(sid, start=True),
                           mode="restart", start=frac,
                           fade_in=m.fade_in if frac == 0 and not lined(m) else 0.0,
                           fade_out=m.fade_out, line=m.volume_line or None,
                           only=("main", "obs") if m.only_them else None)
            mw.tickctl._wake()
        elif m and sid in mw.cachectl.sleeping:   # a long one asleep: read in, then it plays
            self.play(sid)
            if sid in self._wanted:   # from where the seek bar is, once it's in (loaded())
                self._wanted_seek.add(sid)

    def _space_action(self):
        """What Space does on the tab showing (ui/window/spacekey.py): play / pause the
        player's sound on Sounds, play / stop the radio on Radio; None elsewhere.
        Nothing to play on Sounds: nothing, not a press of the button clicked last
        (the mini player's Bun button turned the window back into Bun). Settings open
        over a tab: None, so Space ticks the box you clicked there, as anywhere."""
        mw = self.mw
        if mw.setctl.settings_up():
            return None
        page = mw.tabs.currentWidget()
        if page is mw.sounds_page:
            return self.toggle_play_pause if mw.current else _nothing
        if page is mw.radio_page:
            return getattr(mw.radio, "toggle_play", None)
        return None

    def space_pad(self, sid: str):
        """Space on a pad: pause or resume it while it's playing (or paused), like a
        media player; play it when it isn't."""
        mw = self.mw
        if mw.engine.state(sid):
            self.select(sid)
            st = mw.engine.state(sid)
            mw.engine.set_paused(sid, not (st is not None and st[1]))
            mw.tickctl._wake()
        else:
            self.play(sid)

    def stop_current(self):
        """The player's ■. A second press within a double-click of the first that
        would stop a different sound is a double click (or a bouncy mouse): the queue's
        next sound had already taken the player, and it went too."""
        mw = self.mw
        if mw.current:
            self._stop_one(mw.current)
        mw.start_frac = 0.0

    def skip_next(self):
        """The player's ⏭ (and its hotkey): the next sound in Up next starts now. The
        board's queue waits for every pad sound, so they all make way (as Play all
        does); a web search's Up next waits for its song. Nothing waiting: it stops
        the player's sound, like ■."""
        mw = self.mw
        if self._queue:
            for sid in mw.engine.playing():   # (it waits for a web search's song too)
                if self.in_the_way(sid) or sid == LINK_ID:   # (a loop plays on)
                    mw.engine.stop(sid)
            mw.searchctl._drop_link()
            self._next_in_queue()
        elif mw.linkbar.up_next():
            self._make_way()   # it waits for your sounds too
            mw.linkbar.play_next()
        elif mw.current:
            self._stop_sound(mw.current)
            mw.start_frac = 0.0
        else:
            self.cue("fail")
            return
        mw.tickctl._wake()

    def _stop_one(self, sid: str):
        """A ■ for one sound (the player's, or a Now playing chip's). A second press
        within a double-click of one that stopped a different sound does nothing: the
        player had moved to the next sound, or the chips row was remade and the next
        sound's ■ slid in under the mouse, and a double click (or a bouncy mouse)
        stopped that one too, so stopping one sound stopped two or all of them."""
        now, (at, was) = time.monotonic(), self._stopped_at
        if was and sid != was and now - at < QApplication.doubleClickInterval() / 1000:
            return
        self._stopped_at = (now, sid)
        self._stop_sound(sid)

    def _stop_sound(self, sid: str):
        """Stop one sound. If it was the player's and others still play, the player
        moves to the newest of them, so its ⏸ / ■ reach them (stopping the shown pad
        used to leave a web search's sound playing with no way back to it)."""
        mw = self.mw
        mw.engine.stop(sid)
        self._drop_wanted(sid)   # still being read in: it doesn't start once it's in
        if sid == LINK_ID:   # a web song isn't on the board: stopped, it leaves the player
            mw.searchctl._drop_link()
        if sid != mw.current and mw.current:
            return
        others = [s for s in mw.engine.playing()
                  if s != sid and (s in mw._meta or s == LINK_ID)]
        if others:
            self.select(others[-1])

    def _seek_preview(self, v):
        mw = self.mw
        if self._seeking:
            m = mw.meta(mw.current) if mw.current else None
            if m:
                length = self.length(m)
                mw._set_np_time(fmt_pos(v / 1000 * length, length))

    def length(self, m) -> float:
        """How long what the sound plays is, in seconds: its audio as it is now, which
        an open Edit sound window's unsaved trim has cut already (m.duration is the
        saved length until Save)."""
        data = self.mw.audio.get(m.id)
        return len(data) / SR if data is not None and len(data) else m.duration

    def do_seek(self, slider=None):
        mw = self.mw
        self._seeking = False
        if not mw.current:
            log.debug("seek bar let go: no sound picked")
            return
        frac = (slider or mw.seek).value() / 1000
        found = mw.engine.seek(mw.current, frac)
        log.debug("seek bar let go: %s to %.3f, %s", mw.current, frac,
                  "sent to its voice" if found else "not playing: ▶ starts there")
        if not found:
            mw.start_frac = frac   # not playing: ▶ will start from here

    def previewing_pad(self, sid: str) -> bool:
        return self._pad_preview == sid and (
            time.monotonic() < self._preview_wait or
            self.mw.engine.state(sid + ":pad:preview") is not None)

    def preview_pad(self, sid: str, *, stop=False):
        """Listen to one saved pad without changing normal playback or its queue."""
        mw = self.mw
        if stop and self._pad_preview != sid:
            return   # an old chip mustn't stop a newer preview
        if self._pad_preview is not None:
            mw.engine.stop(self._pad_preview + ":pad:preview")
        self._pad_preview = None
        self._preview_wait = 0.0
        m = mw.meta(sid)
        if stop or m is None or mw.lockctl.refuse(sid):
            return
        data = mw.audio.get(sid)
        if data is None:
            self._pad_preview = sid
            self._preview_wait = time.monotonic() + WANTED_S
            mw.cachectl.wake(sid)
            mw.toast(_("“{name}” is still loading…", name=html.escape(m.name)), "warn")
            return
        v = mw.engine.play(sid + ":pad:preview", data, mw.gain_for(m, m.headphone_volume),
                           preview=True, fade_in=0.0 if lined(m) else m.fade_in,
                           fade_out=m.fade_out, line=m.volume_line or None)
        if v is None:
            mw.toast(_("No headphones to play it in: pick them on the Setup tab."), "warn")
            return
        self._pad_preview = sid
        mw.tickctl._wake()

    def preview(self, sid, volume=None, fx=None, fades=None, done=None, at: float = 0.0,
                quiet: bool = False) -> str:
        """Play a sound to your headphones only. With `fx` (the Edit dialog's unsaved
        effects) it's rendered with those first, in the background; `fades` is the
        dialog's unsaved (fade in, fade out[, its volume line]). Returns
        "playing", "rendering" (then `done(ok)` is called when it plays or fails) or
        "missing" (not loaded). `at`: from that share (0..1) of the way through;
        `quiet`: no toast while it renders (it follows an edit, or a drag on the
        waveform)."""
        mw = self.mw
        m = mw.meta(sid)
        data = mw.audio.get(sid)
        if not m or data is None or mw.lockctl.locked(sid):
            if m and data is None:
                mw.cachectl.wake(sid)   # asleep (Release RAM): in by the next try
            return "missing"
        gain = mw.gain_for(m, volume)
        fade_in, fade_out, line = ((*fades, [])[:3] if fades is not None
                                   else (m.fade_in, m.fade_out, m.volume_line))
        self._preview_fades: dict[str, Any] = {"fade_in": 0.0 if line else fade_in,
                                               "fade_out": fade_out, "line": line or None}
        if fx is None or soundfx.key(fx) == soundfx.key(m.fx):
            self.drop_preview()   # an effects render still going mustn't play over it
            self.preview_of[sid] = (m.fx, 0.0, 1.0)
            mw.engine.play(sid + ":preview", data, gain, mode="restart", preview=True,
                           start=min(max(at, 0.0), 0.999), **self._preview_fades)
            return "playing"
        self.drop_preview()
        gen = self._preview_gen
        self._preview_done = done
        if not quiet:
            mw.toast(_("Rendering the preview…"), "busy", key="preview")

        def answer(out):
            return (sid, out, gain, gen) if gen == self._preview_gen else worker.SKIP

        def run():
            try:
                if stream.long_enough(m):   # played from its file, if a stream can make these
                    out = stream.open_stream(m, fx=fx)
                    if out is not None:
                        self._preview_info = (gen, (fx, 0.0, 1.0), at)
                        return answer(out)
                src = load_original(m)
                if len(src) > PREVIEW_WHOLE_S * SR:   # long: only what plays first
                    part, pfx = soundfx.preview_part(src, fx, PREVIEW_S, at)
                    out = soundfx.render(part, pfx)
                    kept = len(soundfx.trim(src, fx)) or 1
                    # (one assignment: read on the UI thread with its answer)
                    self._preview_info = (gen, (fx, at, min(1.0, len(part) / kept)), 0.0)
                elif len(src) <= PREVIEW_MEM_S * SR:
                    # short: in memory (or the file a save of these effects made)
                    out = library.load_cached(m.id, soundfx.key(fx))
                    if out is None:
                        out = library.to_int16(soundfx.render(src, fx))
                    self._preview_info = (gen, (fx, 0.0, 1.0), at)
                else:
                    # into the cache file for these effects: saving them afterwards
                    # finds it rendered
                    out = library.render_cached(m.id, src, fx,
                                                cancel=lambda: gen != self._preview_gen)
                    self._preview_info = (gen, (fx, 0.0, 1.0), at)
            except library.Cancelled:
                return worker.SKIP   # a newer preview (or the dialog closed): nothing to play
            return answer(out)
        worker.run(run, mw.bridge.preview, "fx-preview", error=lambda _e: answer(None),
                   owner=mw)
        return "rendering"

    def drop_preview(self):
        """Forget an effects preview still rendering (a newer preview, or its Edit
        dialog closed): it won't play, and the status stops saying it's rendering.
        Its done() isn't called: the dialog it belongs to may be gone."""
        mw = self.mw
        self._preview_gen += 1
        if self._preview_done is not None:
            self._preview_done = None
            mw.unsay("preview")

    def _on_fx_preview(self, sid, data, gain, gen=None):
        mw = self.mw
        if gen is not None and gen != self._preview_gen:
            return   # dropped while it rendered (checked here too: the signal is queued)
        mw.unsay("preview")
        done, self._preview_done = self._preview_done, None
        if done is not None:
            done(data is not None)
        if data is None:
            mw.toast(_("Couldn't render the preview with these effects (see the log)."), "warn")
            return
        start = 0.0
        info = self._preview_info
        if info is not None and info[0] == gen:
            self.preview_of[sid], start = info[1], info[2]
        # its own id: it mustn't share the pad's resample cache or its preview voice
        mw.engine.stop(sid + ":preview")   # (the saved one, when it moved on from that)
        mw.engine.play(sid + "~fx:preview", data, gain, mode="restart", preview=True,
                       start=min(max(start, 0.0), 0.999), **getattr(self, "_preview_fades", {}))

    def on_live_speed(self, speed: float, pitch: float, keep: bool):
        mw = self.mw
        e = mw.engine
        e.sound_speed, e.sound_pitch, e.sound_keep_pitch = speed, pitch, keep

    def play_random(self, category: str | None = None) -> str | None:
        """Play a random loaded sound from `category` (None = the one showing, "" = all
        of them): each comes up once before any repeats. Returns its id."""
        mw = self.mw
        cat = mw.cfg.category if category is None else category
        if cat and cat not in mw.cfg.categories:
            return None
        pool = [m.id for m in mw.cfg.sounds   # All: not the categories hidden from it
                if library.in_view(m.tags, cat, hidden=mw.cfg.hidden_from_all)
                and mw.cachectl.playable(m.id)]
        sid = self.shuffle.next(cat, pool)
        if sid is None:
            self.cue("fail")
            mw.toast(_("No sounds in “{cat}” to play yet", cat=html.escape(cat)) if cat
                       else _("No sounds to play yet"), "warn")
            return None
        self.play(sid)
        return sid

    def cue(self, kind: str | tuple):
        """A short beep in the headphones only (others never hear it), so a hotkey pressed
        in-game is confirmed without looking at the app. `kind` is a CUES name or the
        notes themselves (Hz; 0 = a gap)."""
        mw = self.mw
        if not mw.cfg.cue_sounds or mw.engine.mon_stream is None:
            return
        notes, n = mw.CUES[kind] if isinstance(kind, str) else kind, int(0.075 * SR)
        t = np.arange(n) / SR
        env = np.minimum(1.0, np.minimum(t, t[::-1]) / 0.008)   # 8 ms fade in/out
        tone = np.concatenate([np.sin(2 * np.pi * f * t) * env for f in notes]) * 0.18
        mw.engine.play("__cue__", np.stack([tone, tone], 1).astype(np.float32), 1.0,
                         mode="restart", preview=True)

    def _stop_all_clicked(self):
        mw = self.mw
        usage.used("stop-all")
        self.stop_all()
        # only an icon on the rail: a tick for a moment says it worked
        icons.set_icon(mw.stop_btn, "check", "live_text", size=sidebar.ICON, gap=False)
        QTimer.singleShot(1200, mw.stop_btn,   # (the button: never after it's gone)
                          lambda: icons.set_icon(mw.stop_btn, "stop", "danger_text",
                                                 size=sidebar.ICON))
        card = mw.rail.output.stop if mw.rail.output else None
        if card is not None:   # the open card's Stop all: the same tick
            icons.set_icon(card, "check", "live_text", gap=False)
            QTimer.singleShot(1200, card, lambda: icons.set_icon(card, "stop", "danger_text",
                                                                 gap=False))

    def play_last(self):
        mw = self.mw
        if self._last_sid is None or mw.meta(self._last_sid) is None:
            self.cue("fail")
        else:
            self.play(self._last_sid)

    def _pause_clicked(self):
        """Pause everything playing (sounds and the radio), or bring it all back. A
        station is live, so pausing it stops it and Play turns the same one back on."""
        mw = self.mw
        usage.used("pause")
        playing = mw.engine.playing()
        radio_on = mw.radio.is_active()
        if radio_on or any(not paused for _p, paused in playing.values()):
            if any(not paused for _p, paused in playing.values()):
                mw.engine.pause_all()   # something still plays: pauses them all
            if radio_on:
                mw._radio_paused = getattr(getattr(mw.radio, "player", None), "station", None)
                mw.radio.stop()
        else:
            if playing:
                mw.engine.pause_all()   # all paused: resumes them
            station, mw._radio_paused = mw._radio_paused, None
            play = getattr(mw.radio, "play", None)   # (the Radio tab switched off: none)
            if station is not None and play is not None:
                play(station)
        mw.tickctl._wake()

    def loaded(self, sid: str):
        """A sound finished loading: play it if it was pressed while it loaded, and
        not too long ago (a press from long before would come as a surprise)."""
        if self._pad_preview == sid and time.monotonic() < self._preview_wait:
            self.preview_pad(sid)
        self._asked.discard(sid)
        t = self._wanted.pop(sid, None)
        now = self._wanted_now.pop(sid, False)   # (a queue's next one: no queueing again)
        seek = sid in self._wanted_seek
        self._wanted_seek.discard(sid)
        if t is not None and time.monotonic() - t < WANTED_S:
            if seek and sid == self.mw.current and not self.mw.engine.state(sid):
                self.toggle_play_pause()   # ▶ from where the seek bar was dragged to
            else:
                self.play(sid, now=now)

    def not_loaded(self, sid: str, error: str):
        """A sound couldn't be loaded: say why if it was pressed, instead of silently
        ignoring that (a held key let go meanwhile hears it too)."""
        asked = sid in self._asked
        self._asked.discard(sid)
        self._drop_wanted(sid)
        if self._pad_preview == sid and self._preview_wait:
            asked, self._pad_preview, self._preview_wait = True, None, 0.0
        m = self.mw.meta(sid)
        if m is None or not asked:
            return
        why = f": {html.escape(errors.inside(error))}" if error else ""
        self.mw.say(_("<span style='color:{status}'>Can't play “{name}”{why}. If "
                      "the file was moved or deleted, remove the pad and add the "
                      "sound again.</span>", status=theme.status('error'),
                      name=html.escape(m.name), why=why), "error")

    def _drop_wanted(self, sid: str):
        """`sid` was pressed while it was read in, and stopped since: it doesn't start
        once it's in (a hold-to-play key let go, ■, a toggle pad's second press)."""
        self._wanted.pop(sid, None)
        self._wanted_now.pop(sid, None)
        self._wanted_seek.discard(sid)

    def play_auto(self, sid: str, ears: bool = False, volume: float = 1.0,
                  after: tuple[str, float] | None = None) -> str:
        """An autoplay's sound (features/autoplay): once through, whatever its pad's loop or
        Repeat says, at `volume` of its own; `ears`: only you hear it. "playing",
        "loading" (ask again), "making" (its AI voice version plays when it's ready) or
        "no" (it can't play). `after`: it fades in from that song (engine.play)."""
        mw = self.mw
        m, data = mw.meta(sid), mw.audio.get(sid)
        p = mw.pads.get(sid)
        if m is None or (p is not None and p.state == "error") or mw.lockctl.refuse(sid):
            return "no"
        if data is None:
            mw.cachectl.wake(sid)
            return "loading"
        live = getattr(mw, "livesetups", None)
        if live is not None and not ears:
            data = live.for_play(sid, data, auto=True)
            if data is None:
                return "making"
        mw.cachectl.used(sid)
        v = mw.engine.play(sid, data, mw.gain_for(m) * volume,
                           mon_gain=mw.gain_for(m, m.headphone_volume) * volume,
                           mode="restart", fade_in=0.0 if lined(m) else m.fade_in,
                           fade_out=m.fade_out, line=m.volume_line or None,
                           only="mon" if ears else ("main", "obs") if m.only_them else None,
                           after=after)
        mw.tickctl._wake()
        if v is not None and after:
            self.said_fade(after)
        return "no" if v is None else "playing"

    def drop_auto(self, sid: str):
        """An autoplay stopped or skipped: its sound stops too."""
        self.mw.engine.stop(sid)

    def stop_all(self):
        """Stop everything: the sounds, the radio, the programs and the voices."""
        mw = self.mw
        mw._radio_paused = None
        self._drop_coming()
        mw.engine.stop_all()
        # in_turn: a key's or a phone's voice, station or program still waiting for its tab
        # to be made was asked for before this, so it's off again too
        mw.tabctl.in_turn("radio", lambda: mw.radio.stop())
        mw.tabctl.in_turn("apps", lambda: mw.apps.stop_all())
        # (the voice changer and the other voices go off too)
        mw.tabctl.in_turn("voice", lambda: mw.voice.stop_all())

    def stop_sounds(self):
        """Stop all sounds: what's playing, queued or about to start. The radio, the
        programs and the voices (a line being said too) carry on."""
        self._drop_coming()
        self.mw.engine.stop_all(keep=TTS_SID)

    def _drop_coming(self):
        """Nothing starts by itself after a Stop all: autoplay, the queue, waits."""
        mw = self.mw
        if run := getattr(mw.autoplay, "run", None):
            run.stop_all()
        self._pad_preview = None
        self._preview_wait = 0.0
        self._wanted.clear()
        self._asked.clear()
        self._wanted_now.clear()
        self._wanted_seek.clear()
        self._queue.clear()
        self._say_queue()
        mw.linkbar.drop_up_next()
        for sid in list(self._waiting):
            self._cancel_waiting(sid)
        mw.triggers.cancel_pending()
        # Repeat stays on (only its button turns it off): the next song started loops
        self._repeat_sid, self._repeat_seen = None, False

    def _update_chips(self, playing, force: bool = False):
        """The row over the player: every sound playing, each with its own ■, then Up
        next (_update_up_next). A
        web search / link's Play once counts too: it isn't a pad, but it plays over
        them and needs its own ■. One rule, whatever
        played before: a sound has a chip while it plays. (The row used to show only
        for two or more, so stopping one of two hid the other's chip too and it looked
        like ■ had stopped both.) `force`: Up next's list remade even when nothing changed (a
        dragged row put back)."""
        mw = self.mw
        if len(playing) <= 1:   # quiet or one sound: no need to visit every pad each tick
            ids = tuple(s for s in playing if s in mw.pads)
        else:   # overlapping sounds: keep their chips in board order
            ids = tuple(s for s in mw.pads if s in playing)
        if LINK_ID in playing:
            ids += (LINK_ID,)
        # a paused one is under Paused, not Now playing: a song paused before a
        # Community sound played said it was still playing
        paused = tuple(s for s in ids if playing[s][1])
        # the link's chip says its name: another link (or Community sound) played over
        # it is the same voice, so its name is part of what's compared
        link = m.name if LINK_ID in ids and (m := mw.meta(LINK_ID)) is not None else ""
        preview = self._pad_preview
        if preview is not None and preview + ":pad:preview" not in playing:
            preview = None
        auto = getattr(mw, "autoplay", None)
        run = getattr(auto, "run", None)
        autos = tuple(a.id for a in run.running()) if run is not None else ()
        key = (ids, paused, link, preview, autos)
        self._update_up_next(force)
        if key != mw._chip_ids:
            mw._chip_ids = key
            while mw._chips_hl.count():
                item = mw._chips_hl.takeAt(0)
                w = item.widget() if item else None
                if w:
                    w.hide()   # gone now: made while the row was hidden, it was never
                    w.deleteLater()   # laid out and drew at Qt's 640x480 until deleted
            mw._chips = {}
            self._wide_chip = None
            # Now playing first, then Up next: one line, read the way the app reads
            # (the Flow mirrors it in Arabic)
            groups = ((_("Now playing"), [s for s in ids if s not in paused]),
                      (_("Paused"), list(paused)))
            for title, group in groups:
                if not group:
                    continue
                lbl = QLabel(title)
                lbl.setObjectName("muted")
                mw._chips_hl.addWidget(lbl)
                for sid in group:
                    chip = self._chip(sid)
                    mw._chips_hl.addWidget(chip)
                    mw._chips[sid] = chip
                    if self._wide_chip is None:
                        self._wide_chip = chip
                        chip.setProperty("grows", True)   # (PillRow)
            if preview is not None:
                lbl = QLabel(_("Private preview"))
                lbl.setObjectName("muted")
                mw._chips_hl.addWidget(lbl)
                mw._chips_hl.addWidget(self._chip(preview, private=True))
            self._chip_groups = groups
            for p in mw.editctl.players():   # Edit sound's players have them too
                p.set_chips(groups, self._chip)
            self._auto_put = None
            if autos and auto is not None:   # the running autoplays, on every tab
                from soundboard.features.autoplay.tab import chip as auto_chip
                lbl = QLabel(_("Autoplay"))
                lbl.setObjectName("muted")
                mw._chips_hl.addWidget(lbl)
                c, self._auto_put = auto_chip(
                    auto.run, lambda: mw.tabs.setCurrentIndex(mw.tabs.indexOf(auto)))
                mw._chips_hl.addWidget(c)
            self._fit_chip_name()
            # at least a line high, taller when the chips wrap (the Flow's height for
            # its width); a row that shrank and grew back with every overlapping
            # sound resized and repainted the whole board under it
            mw.playing_row.setMinimumHeight(CHIPS_ROW_H + 2 * PILL_PAD)   # (+ its pill's room)
            # (its left end: words, "Now playing", get a text's room)
            mw.playing_row.setContentsMargins(TEXT_PAD, PILL_PAD, PILL_PAD, PILL_PAD)
            mw.playing_row.setVisible(bool(ids or preview or autos))
            mw.transctl._show_transport()   # the card round it, on every tab
            if mw.playing_row.isVisible():
                # laid out now, the name cut to the room that leaves: a new chip was
                # drawn on a line of its own first
                for i in range(mw._chips_hl.count()):
                    if (it := mw._chips_hl.itemAt(i)) and (c := it.widget()):
                        c.show()   # (Qt shows it later: not measured until then)
                mw._pill_row.activate()   # (the room, the name in it, then its new size)
                self._fit_chip_name()
                if (wide := self._wide_chip) is not None and (box := wide.layout()):
                    box.activate()
                    wide.updateGeometry()   # (its old size is kept until then)
                for row in (mw._pill_row, mw._chips_hl):
                    row.invalidate()
                    row.activate()
        for p in mw.editctl.players():
            p.mark_chip(mw.current)
        for sid, chip in mw._chips.items():
            sel = "true" if sid == mw.current else "false"
            if chip.property("sel") != sel:
                chip.setProperty("sel", sel)
                chip.style().unpolish(chip)
                chip.style().polish(chip)

    def _autos_next(self) -> list:
        run = getattr(getattr(self.mw, "autoplay", None), "run", None)   # (its tab made)
        return run.up_next() if run is not None else []

    def _whose(self) -> str:
        """Beside the list's heading when autoplays are in it (their sounds never end):
        how many wait in the queue, and their names. "": just the list's own count."""
        autos = [a.name for a, *_x in self._autos_next()]
        n = len(self._queue) + len(self.mw.linkbar.up_next())
        return " · ".join([str(n)] * bool(n) + autos) if autos else ""

    def _update_up_next(self, force: bool = False):
        """Up next beside them: the next sounds' names in the order they play, and its
        list, when it's open. Nothing is touched while they stay the same."""
        mw = self.mw
        queue, links = tuple(self._queue), tuple(mw.linkbar.up_next())
        autos = self._autos_next()
        names = [m.name for s in queue[:NAMES] if (m := mw.meta(s)) is not None]
        names += links[:NAMES]
        names += [m.name for _a, ids, _last in autos for s in ids
                  if (m := mw.meta(s)) is not None]
        key = (names, queue, links, [(a.id, ids, last) for a, ids, last in autos])
        if key == self._next_key and not force:
            return
        self._next_key = key
        waiting = len(queue) + len(links)
        more = sum(len(ids) for _a, ids, _last in autos)
        mw._up_next_chip.set_items(names[:NAMES], waiting, waiting + more if all(
            last for *_x, last in autos) else None)
        pop = mw._up_next_popup
        if pop is not None and pop.isVisible():
            if names:
                pop.show_items(self._up_next_items(), self._whose())
            else:
                pop.close()
        mw.transctl._show_transport()   # (on another tab the card comes with what waits)

    def _chip(self, sid: str, *, private=False) -> QFrame:
        """One sound's chip: its name (into the player) and its own ■."""
        m = self.mw.meta(sid)
        chip = QFrame()
        chip.setObjectName("chip")
        ch = QHBoxLayout(chip)
        ch.setContentsMargins(4, 2, 2, 2)
        ch.setSpacing(0)   # the ■ midway between the name's end and the chip's
        full = m.name if m else sid
        name = QPushButton(chip.fontMetrics().elidedText(   # && : "R&B" not "RB"
            full, Qt.TextElideMode.ElideRight, CHIP_NAME_W).replace("&", "&&"))
        name.setObjectName("chipname")
        name.setProperty("stopnext", True)
        chip.setProperty("full_name", full)
        chip.setProperty("shown_name", name.text().replace("&&", "&"))
        stop = QPushButton()
        stop.setObjectName("chipstop")
        if private:
            icons.set_icon(name, "headphones", "accent", size=16)
            name.setToolTip(_("Preview (only you hear it)"))
            name.clicked.connect(lambda: self.mw.padctl.open_audio(sid, name))
            stop.setAccessibleName(_("Stop listening"))
            stop.clicked.connect(lambda: self.preview_pad(sid, stop=True))
        else:
            name.setToolTip(_("Show this sound in the player (keeps playing)"))
            name.clicked.connect(lambda: self.select(sid))
            stop.setAccessibleName(_("Stop this sound"))
            stop.clicked.connect(lambda: self._stop_one(sid))
        icons.set_icon(stop, "stop", "danger_text", size=12)
        stop.setFixedSize(24, 24)
        ch.addWidget(name)
        ch.addWidget(stop)
        return chip

    def _up_next_items(self) -> list[Waiting]:
        """Everything waiting to play, in order: the board's queued sounds, web search /
        link songs, which wait for them (TickControl), then what a running autoplay plays;
        each with what clicking its name and its ✕ do."""
        mw = self.mw
        links = tuple(mw.linkbar.up_next())
        queue = tuple(self._queue)
        waiting: list[Waiting] = []
        for i, sid in enumerate(queue):
            m = mw.meta(sid)
            waiting.append(Waiting(
                m.name if m else sid,
                lambda __=False, s=sid: self.select(s),
                lambda __=False, i=i, q=queue: self._unqueue(i, q),
                lambda __=False, i=i, q=queue: self._play_queued_now(i, q),
                lambda to, i=i, q=queue: self._move_queued(i, to, q), "board"))
        waiting += [
            Waiting(title,   # its name plays it now, as its ▶ does: never over a sound
                    lambda __=False, i=i, q=links: self._play_link_now(i, q),
                    lambda __=False, i=i, q=links: mw.linkbar.drop_up_next(i, q),
                    lambda __=False, i=i, q=links: self._play_link_now(i, q),
                    lambda to, i=i, q=links: self._move_link(i, to, q), "links")
            for i, title in enumerate(links)]
        for a, ids, _last in self._autos_next():
            from soundboard.features.autoplay.coming import coming_items
            waiting += coming_items(mw.autoplay.run, a, ids,
                                    lambda: self._update_up_next(force=True), f"auto{a.id}")
        return waiting

    def _make_way(self):
        """What plays makes way for an Up next sound played now (as ⏭ does): the
        board's sounds (a looping one stays) and a web search's song."""
        mw = self.mw
        for sid in mw.engine.playing():
            if sid == LINK_ID or (sid in mw._meta and not mw._meta[sid].loop):
                mw.engine.stop(sid)

    def _play_queued_now(self, i: int, shown: tuple[str, ...]):
        """A queued sound's ▶ in Up next: it plays now, the rest keep waiting after it.
        A list that's out of date does nothing (a double click hit a moved row)."""
        mw = self.mw
        if tuple(self._queue) != shown or not 0 <= i < len(self._queue):
            return
        usage.used("upnext-play-now")
        sid = self._queue.pop(i)
        self._make_way()
        mw.searchctl._drop_link()
        if mw.meta(sid) is not None and mw.cachectl.playable(sid):
            self.play(sid, now=True)
        self._say_queue()
        self._update_chips(mw.engine.playing())
        mw.tickctl._wake()

    def _play_link_now(self, i: int, shown: tuple[str, ...]):
        """A web search / link song's ▶ in Up next: it plays now."""
        mw = self.mw
        if tuple(mw.linkbar.up_next()) != tuple(shown):
            return
        usage.used("upnext-play-now")
        self._make_way()
        mw.linkbar.play_next(i, shown)
        self._update_chips(mw.engine.playing())
        mw.tickctl._wake()

    def _move_queued(self, i: int, to: int, shown: tuple[str, ...]):
        """A queued sound dragged from place `i` to `to` in Up next."""
        if tuple(self._queue) != shown or not (0 <= i < len(self._queue)
                                               and 0 <= to < len(self._queue)):
            self._update_chips(self.mw.engine.playing(), force=True)   # back as it was
            return
        usage.used("upnext-reordered")
        self._queue.insert(to, self._queue.pop(i))
        self._say_queue()
        self._update_chips(self.mw.engine.playing())

    def _move_link(self, i: int, to: int, shown: tuple[str, ...]):
        """A web search / link song dragged from place `i` to `to` in Up next."""
        mw = self.mw
        if not mw.linkbar.move_up_next(i, to, shown):
            self._update_chips(mw.engine.playing(), force=True)
            return
        usage.used("upnext-reordered")
        self._update_chips(mw.engine.playing())

    def open_up_next(self):
        """The Up next chip: the whole list in a pop-up card above it."""
        mw = self.mw
        usage.used("upnext-opened")
        if not mw._up_next_chip.names:
            usage.used("upnext-opened-empty")
        elif self._autos_next():   # (it lists an autoplay's next sounds)
            usage.used("autoplay-upnext-opened")
        if mw._up_next_popup is None:
            mw._up_next_popup = UpNextPopup(mw, self.clear_up_next)
        mw._up_next_popup.open_at(mw._up_next_chip, self._up_next_items(), self._whose())

    def clear_up_next(self):
        """The list's Clear: nothing waits any more; what plays keeps playing."""
        usage.used("upnext-cleared")
        self._queue.clear()
        self._say_queue()
        self.mw.linkbar.drop_up_next()
        self._update_chips(self.mw.engine.playing())

    def _fit_up_next(self):
        """The row moved or changed size: the open Up next list stays on its chip."""
        pop = self.mw._up_next_popup
        if pop is not None and pop.isVisible():
            pop._place()
        self._fit_chip_name()

    def _fit_chip_name(self):
        """The first playing sound's chip says its whole name when the row has room
        for it on one line (a wide window left most of the row empty beside a cut
        name); a narrow one cuts it at CHIP_NAME_W, and the chips wrap. Up next is at its
        smallest before this name is cut at all; where the row would only just need a
        line more for it, the name gives it the last few px (down to CHIP_LEAST_W)."""
        mw = self.mw
        chip = self._wide_chip
        if chip is None or not qt_valid(chip):
            return
        name = chip.findChild(QPushButton, "chipname")
        box = chip.layout()
        if name is None or box is None:
            return
        name.ensurePolished()
        fm = name.fontMetrics()
        shown = chip.property("shown_name")
        full = chip.property("full_name")
        # measured fresh: a chip whose name just changed still has its old size cached,
        # and fitting to that flipped it between long and short
        box.invalidate()
        extra = chip.sizeHint().width() - fm.horizontalAdvance(shown)   # all but the words
        others = sum(item.sizeHint().width() + CHIPS_GAP
                     for i in range(mw._chips_hl.count())
                     if (item := mw._chips_hl.itemAt(i)) and not item.isEmpty()
                     and item.widget() is not chip)
        # never wider than it was at its shortest: a whole name in the chip's minimum
        # raised the window's, and a window made narrower became the mini player
        pad = name.sizeHint().width() - fm.horizontalAdvance(shown)
        name.setMinimumWidth(pad + fm.horizontalAdvance(
            fm.elidedText(full, Qt.TextElideMode.ElideRight, CHIP_LEAST_W)))
        # the room inside the pill: counting its padding too left the name that much too
        # long, and its chip dropped to a line of its own under "Now playing"
        room = mw.playing_row.contentsRect().width() - others - extra
        width = max(CHIP_LEAST_W if mw._pill_row.beside else CHIP_NAME_W, room)
        text = fm.elidedText(full, Qt.TextElideMode.ElideRight, width)
        if text != shown:
            chip.setProperty("shown_name", text)
            name.setText(text.replace("&", "&&"))

    def _unqueue(self, i: int, shown: tuple[str, ...] | None = None):
        """The ✕ on the queue's chip `i`, of the queue as its row `shown` it. A row
        that's out of date does nothing: the chips are remade on the next tick, so a
        double click (or a bouncy mouse) hit the same ✕ twice, and the second took out
        the sound that had moved into that place. The row is remade at once."""
        mw = self.mw
        if shown is not None and tuple(self._queue) != shown:
            return
        if 0 <= i < len(self._queue):
            del self._queue[i]
            self._say_queue()
            self._update_chips(mw.engine.playing())

    def drop_pending(self, sid: str):
        """`sid` won't start later after all: off the queue, and not when its wait
        before playing is over (what pressed it is gone, e.g. a deleted trigger), and
        not once it's read in (pressed while it was still loading)."""
        self._cancel_waiting(sid)
        self._drop_wanted(sid)
        if sid in self._queue:
            self._queue = [s for s in self._queue if s != sid]
            self._say_queue()

    def _set_pp_icon(self, name: str):
        mw = self.mw
        if name != mw._pp_icon:
            mw._pp_icon = name
            for b in (mw.btn_pp, getattr(mw, "mini_pp", None)):
                if b is not None:
                    icons.set_icon(b, name, "on_accent", size=16)
            for p in mw.editctl.players():
                p.set_icon(name)
