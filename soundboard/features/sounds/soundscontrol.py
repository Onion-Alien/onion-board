"""The board's sounds coming in, in the main window: loading them all (decoded on a worker,
the cache kept), each one's audio arriving, a clip or a recording made into a sound, one
downloaded from a link, several combined into one, moving a pad to another place, and
renaming one.

MainWindow makes one ``SoundsControl`` (``MainWindow.soundctl``); everything here runs on
the UI thread except the decoding it hands to a worker."""
from __future__ import annotations

import copy
import html
import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QTimer, Signal
from shiboken6 import isValid as qt_valid

from soundboard.core.community import achievements
from soundboard.core.diagnostics import errors
from soundboard.core.userdata import trash
from soundboard.core.reports import usage
from soundboard.sounds import library
from soundboard.sounds.storage import edithistory, space
from soundboard.sounds.boards import thumbs
from soundboard.online.tools import ffmpegget
from engine.capture.recorder import Recorded
from engine.playback.engine import SR
from soundboard.i18n import _
from soundboard.sounds.library import (
    PAD_COLORS,
    SoundMeta,
    cache_keep,
    fingerprint,
    load_sound,
    prune_cache,
    save_clip,
)
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.kit import slowsave, worker
from soundboard.ui.window.controller import Controller
from soundboard.features.sounds.imports import importreport
from soundboard.ui.kit.dialogs.crashdialog import free_dialog
from soundboard.ui.kit.controls.seek import SHORT_S, fmt_time
from soundboard.sounds.linkids import PLAY_ID as LINK_ID

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)


def load_workers(count: int) -> int:
    """Threads that load a board's sounds side by side. Most of a sound's load (reading
    its file, the cut shares' FFT, a copy at a 44.1 kHz device's rate) lets go of
    Python's lock, so two or three load a big board about twice as fast as one. A PC
    with few cores keeps one: each thread waiting for Python's lock there spins a core
    that the game, the audio and the window need."""
    return max(1, min(3, (os.cpu_count() or 1) // 4, count))


class SoundsControl(Controller):
    """Loading and adding the sounds of one MainWindow (``mw``)."""
    combined = Signal(object, object, str, str)   # the new sound|None, its audio, error, after

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.combined.connect(self._combined)
        self._load_thread: worker.Job | None = None
        self.sounds_in = threading.Event()   # its sounds are in (it tidies files after that)
        self._loading: set[str] = set()   # sids a load thread is decoding right now
        self._tidied = False   # the first load took out unfinished adds' files
        # sid -> fingerprint a load thread worked out for a sound imported before
        # fingerprints existed: on_loaded stores it (the file is read there, never on
        # the UI thread: 100 such sounds were ~100 file reads while the window came up)
        self._fingerprints: dict[str, str] = {}
        # sid -> the FFmpeg that couldn't read it ("": there was none), for ffmpeg_came
        self._ffmpeg_tried: dict[str, str] = {}
        self._ffmpeg_again: set[str] = set()   # read again by on_loaded: once each

    def _load_all(self, only: set[str] | None = None):
        """Load the sounds that aren't in yet (`only` these), on a worker."""
        # one still being loaded by an earlier call (a pack import or Undo during a slow
        # first load) isn't decoded again: two writers of one cache file garble it
        mw = self.mw
        todo = [m for m in mw.cfg.sounds if m.id not in mw.audio and m.id not in self._loading
                and (only is None or m.id in only)]
        self._loading.update(m.id for m in todo)
        # once, and only with the settings as they were saved: a backup may not know the
        # newest sounds (their files aren't leftovers)
        tidy_adds = not (self._tidied or mw.cfg.read_only or mw.cfg.load_note)
        self._tidied = True
        prev = self._load_thread
        sounds_in = self.sounds_in = threading.Event()

        def one(m):
            try:
                if mw.cachectl.sleeps(m):   # a long one: read in when it's pressed
                    mw.bridge.slept.emit(m.id)
                    return
                data = load_sound(m)   # from the cache after the first run
                if not m.fingerprint:
                    self._fingerprints[m.id] = fingerprint(m.file)
                mw.engine.prepare(m.id, data)
                mw.bridge.loaded.emit(m.id, data, "")
            except Exception as e:  # noqa: BLE001
                log.warning("can't load %s: %s", m.file, e, extra=importreport.words(m.file, e))
                self.not_read(m.id, e)
                mw.bridge.loaded.emit(m.id, None, errors.plain(e))
            finally:
                self._loading.discard(m.id)

        def run():
            t0 = time.monotonic()
            try:
                n = load_workers(len(todo))
                if n <= 1:
                    for m in todo:
                        one(m)
                else:   # (the pool's threads start here, on the load thread: never the UI's)
                    with ThreadPoolExecutor(n, thread_name_prefix="load") as pool:
                        list(pool.map(one, todo))
                if prev is not None:   # done only once the sounds it skipped are, too
                    prev.join()
            finally:
                sounds_in.set()   # the loading screen waits for this, not for what's below
            live = self._live_metas()   # as of now, not of the start
            prune_cache(cache_keep(live))
            if tidy_adds:   # files of adds an earlier run didn't finish (it was closed)
                library.drop_unfinished([m.file for m in live])
            thumbs.prune({m.image for m in live if m.image})
            trash.settle({os.path.normcase(m.file) for m in live})   # removed while open
            trash.prune()   # what's been in Recently deleted for too long
            in_bin, readable = trash.sound_ids()
            if live and readable:   # (never on an empty board: its settings may not have loaded)
                edithistory.tidy({m.id for m in live} | in_bin)
            log.info("loaded %d sounds in %.1fs", len(todo), time.monotonic() - t0)
        self._load_thread = worker.run(run, name="load")

    def not_read(self, sid: str, e: Exception):
        """A load failed (on its thread, before on_loaded hears): which FFmpeg it was, if
        it was one."""
        tried = getattr(e, "ffmpeg", None)
        if tried is None:
            self._ffmpeg_tried.pop(sid, None)
        else:
            self._ffmpeg_tried[sid] = tried

    def ffmpeg_came(self, path: str, fixed: bool = False):
        """The FFmpeg at `path` works. The board loads before that's known, with the first
        copy there is: the sounds a dead one (or none) couldn't read are read again.
        `fixed`: it was just got or repaired, so the ones it couldn't read are too."""
        self._read_again({sid for sid, tried in list(self._ffmpeg_tried.items())
                          if fixed or tried != path})

    def _read_again(self, sids: set[str]):
        mw = self.mw
        again = set()
        for sid in sids:
            p = mw.pads.get(sid)
            if p is None or p.state != "error" or sid in mw.audio:
                continue   # (being read right now: on_loaded has the answer)
            self._ffmpeg_tried.pop(sid, None)
            self._loading.discard(sid)   # (the failed load's own mark, gone in a moment)
            p.state = "loading"
            p.update()
            again.add(sid)
        if again:
            log.info("FFmpeg works: loading %d sound(s) again that needed it", len(again))
            self._load_all(again)

    def on_loaded(self, sid, data, err):
        # removed while it was loading (the index can lag behind cfg.sounds: check both)
        mw = self.mw
        if (sid != LINK_ID and sid not in mw._meta
                and all(m.id != sid for m in mw.cfg.sounds)):
            for i, (m, index, _d) in enumerate(mw.rmctl._removed):
                if m.id == sid:   # still undo-able: keep the audio with it
                    mw.rmctl._removed[i] = (m, index, data)
                    return
            mw.engine.forget(sid)   # gone for good: don't keep its audio around
            return
        p = mw.pads.get(sid)
        if data is not None:
            mw.audio[sid] = data
            m = mw.meta(sid)
            if m and abs(m.duration - len(data) / SR) > 0.005:   # effects change the length
                m.duration = len(data) / SR
                mw._save_later()
            fp = self._fingerprints.pop(sid, None)
            if m and not m.fingerprint:   # sounds imported before fingerprints existed
                # (worked out by the load thread; another loader's: read here)
                m.fingerprint = fp if fp is not None else fingerprint(m.file)
                mw._save_later()
        if p:
            p.state = "ready" if data is not None else "error"
            p.error = err
            p.update()
        if data is not None:
            self._ffmpeg_tried.pop(sid, None)
            mw.playctl.loaded(sid)   # pressed while it loaded: it plays now
        else:
            # a dead FFmpeg was still reading it as the check found the one that works
            h, tried = mw.ffmpeg, self._ffmpeg_tried.get(sid)
            if (h is not None and h.state == ffmpegget.OK and tried not in (None, h.path)
                    and sid not in self._ffmpeg_again):
                self._ffmpeg_again.add(sid)
                self._read_again({sid})
                return   # (a press waits for that one)
            mw.playctl.not_loaded(sid, err)

    def _live_metas(self) -> list[SoundMeta]:
        """Every sound whose files must be kept: the library, and removed ones that
        can still be undone."""
        mw = self.mw
        return list(mw.cfg.sounds) + [m for m, _i, _d in list(mw.rmctl._removed)]

    def add_to_board(self, meta: SoundMeta, after: SoundMeta | None = None):
        """A new sound on the board, in the category showing (_tag_new), right after
        `after` or at the end: saved, and its pad made."""
        mw = self.mw
        mw.catctl._tag_new(meta)
        if after is None:
            mw.cfg.sounds.append(meta)
        else:
            mw.cfg.sounds.insert(mw.cfg.sounds.index(after) + 1, meta)
        mw._save_now()
        mw._rebuild_pads()

    def ask_combine(self, sid: str):
        """The pad menu's Combine with another sound: pick which, their order and the new
        sound's name; they're joined in the background (sounds.combine)."""
        mw = self.mw
        from soundboard.features.sounds.editor.combinedialog import CombineSoundsDialog
        dlg = CombineSoundsDialog(mw, list(mw.cfg.sounds), sid)
        dlg.accepted.connect(lambda: self.combine(dlg.ids(), dlg.name.text().strip(), sid))
        dlg.finished.connect(dlg.deleteLater)
        dlg.open()

    def combine(self, sids: list[str], name: str, after: str):
        """A new sound of `sids` one after another, as each plays on its pad; its own pad
        goes next to `after`'s."""
        mw = self.mw
        metas = [m for m in map(mw.meta, sids) if m is not None]
        if len(metas) < 2:   # (removed while the window was open)
            return
        from soundboard.sounds.clips import combine
        parts = [combine.Part(copy.deepcopy(m), mw.gain_for(m)) for m in metas]
        color = metas[0].color
        mw.toast(_("Combining the sounds…"), "busy")

        def run():
            meta, data = combine.combine(parts, name, color)
            mw.engine.prepare(meta.id, data)
            achievements.combined(meta.id, [m.id for m in metas])
            return meta, data, "", after
        worker.run(run, self.combined, "combine", owner=mw,
                   error=lambda e: (None, None, errors.plain(e), after))

    def _combined(self, meta: SoundMeta | None, data, err: str, after: str):
        mw = self.mw
        if meta is None:
            log.warning("couldn't combine sounds: %s", err)
            usage.used("combine-failed")
            mw.tell(_("Couldn't combine the sounds"), err, "error")
            return
        log.info("combined sounds into %s", meta.id)
        usage.used("combine-sounds")
        mw.audio[meta.id] = data
        self.add_to_board(meta, after=mw.meta(after))
        self._added_toast(meta)
        self.check_library_limit([meta.id])

    def on_clip(self, data, name, done: Callable[[SoundMeta | None, str], None] | None = None,
                picture: str = ""):
        """A clip (from the Radio, Apps or Voice tab, the mic, instant replay or Ctrl+V)
        becomes a normal sound pad. `data`: its audio, or a function that gives it. It's
        written on a worker, a quit waits for it (ui/kit/slowsave.py): a 10-minute one took
        10 s to encode, and the window stood still meanwhile. `picture`: one to copy onto
        its pad. `done(the sound, "")` says it's on the board, `done(None, why)` that it
        isn't ("" if there was no sound in it); without `done`, whoever sent it is told
        with its clip_done(error, sound)."""
        mw, src = self.mw, self.sender()
        recorded = data if isinstance(data, Recorded) else None

        def work():
            audio: Any = data() if callable(data) else data
            if not len(audio):
                if recorded is not None:
                    recorded.let_go()
                return None
            meta, stored = save_clip(audio, name, PAD_COLORS[0])
            if recorded is not None:
                recorded.let_go()
            if not mw._shut_down:
                mw.engine.prepare(meta.id, stored)
            return meta, stored

        def again():
            slowsave.start(mw, work, saved)

        def saved(out, error: str):
            meta = None
            if out is not None:
                meta, stored = out
                meta.color = PAD_COLORS[len(mw.cfg.sounds) % len(PAD_COLORS)]
                if picture:
                    thumbs.set_image(meta, picture)
                self._clip_added(meta, stored)
            if done is not None:
                done(meta, error)
            elif src is not None and qt_valid(src) and hasattr(src, "clip_done"):
                # (a recording that couldn't be saved is still there: Try again)
                more = (again,) if error and recorded is not None else ()
                src.clip_done(error, meta, *more)   # pyright: ignore[reportAttributeAccessIssue]  # (hasattr)
            elif error:   # (its tab may be switched off by now)
                errors.warn(mw, _("Couldn't save clip"), error)
        again()

    def _clip_added(self, meta: SoundMeta, data):
        mw = self.mw
        mw.audio[meta.id] = data
        usage.used("clip")
        usage.step(mw.cfg, "added-sound")
        if mw._shut_down:   # saved while the app closes: there's only the list to put it in
            mw.catctl._tag_new(meta)
            mw.cfg.sounds.append(meta)
            mw.cfg.save()
            return
        self.add_to_board(meta)
        self._added_toast(meta)
        self.check_library_limit([meta.id])

    def record_dialog(self, quick: bool = False):
        """Sounds tab → Record: record a sound with the mic, or a bit of what's playing.
        The window doesn't block the board: pads, web results, the radio and Space
        still work while it's open (to play what's being recorded). `quick` (the Voice
        tab's Record): it starts recording your voice straight away."""
        mw = self.mw
        from soundboard.features.sounds.imports.recordmic import RecordDialog
        d = getattr(self, "_record_dlg", None)
        if d is not None:   # already open: bring it forward
            d.raise_()
            d.activateWindow()
            return

        # (asked for each time: the Voice tab can be let go and made again while it records)
        def voice_on() -> bool:
            on = getattr(getattr(mw, "voice", None), "is_active", None)
            return bool(on()) if on is not None else False

        def open_devices():
            mw.tabs.setCurrentWidget(mw.setup_page)

        def told(ok: bool):   # the window with the take in it closes once it's really saved
            if d is not None and qt_valid(d):
                d.saved_later(ok)
            elif d is not None:
                d.let_go()

        def recordings():
            return getattr(getattr(mw, "voice", None), "recordings", None)

        if quick and recordings() is not None:
            from soundboard.features.apps import clipsaving
            from soundboard.sounds.clips.clipshelf import VoiceClip, newest
            names = lambda: [c.name for c in newest(VoiceClip).snapshot()]  # noqa: E731

            def save(data, name, picture: str = "") -> bool | None:
                """The Voice tab's Record keeps it in the tab's Recordings."""
                def done(clip, error):
                    told(clip is not None)
                    if clip is None:
                        errors.warn(mw, _("Couldn't save clip"), error)
                    elif (recs := recordings()) is not None:
                        recs.title.setChecked(True)
                        recs.list.setFocus()
                    else:   # its tab was let go: unfolded once it's opened again
                        mw.set_option("voice_clips_expanded", True)
                clipsaving.keep(mw, newest(VoiceClip), lambda: data, name,
                                _("My changed voice") if RecordDialog.last_source == "fx"
                                else _("My voice"), done)
                return None   # (`told` says)
        else:
            names = lambda: [m.name for m in mw.cfg.sounds]  # noqa: E731

            def save(data, name, picture: str = "") -> bool | None:
                self.add_recording(data, name, picture, told)
                return None
        d = RecordDialog(mw.engine, voice_on, names, save, open_devices, mw,
                         playing_name=self._playing_name,
                         playing_picture=self._playing_picture)
        self._record_dlg = d

        def closed(_r):
            self._record_dlg = None
            # after its own signal returns; tied to `d`, so nothing runs if the window
            # (and the dialog with it) is gone first
            QTimer.singleShot(0, d, lambda: free_dialog(d))
        d.finished.connect(closed)
        d.setModal(False)
        d.show()
        if quick:
            d.quick_start()

    def _playing_name(self) -> str:
        """What's playing now, for naming a recording of it: the player's sound (a pad
        or a web result) or the radio station; "" for nothing."""
        mw = self.mw
        sid = mw.current
        st = mw.engine.state(sid) if sid else None
        if st is not None and not st[1]:
            m = mw.meta(sid)
            if m is not None:
                return m.name
        station = getattr(getattr(mw.radio, "player", None), "station", None)
        return station.name if station is not None else ""

    def _playing_picture(self) -> str:
        """The picture of the pad playing now ("" for none, or not a pad), for a
        recording of it."""
        mw = self.mw
        sid = mw.current
        st = mw.engine.state(sid) if sid else None
        m = mw.meta(sid) if st is not None and not st[1] else None
        return m.image if m is not None and m.image and Path(m.image).is_file() else ""

    def add_recording(self, data, name, picture: str = "",
                      told: Callable[[bool], None] | None = None):
        """A mic recording becomes a pad: selected and scrolled to (on_clip's toast says
        so: one, never a second "Added" on top of it). `picture`: the picture of the pad
        it was recorded from (copied onto it). `told(ok)` once it's saved, or isn't."""
        mw = self.mw

        def done(meta, error: str):
            if told is not None:
                told(meta is not None)
            if meta is None:
                errors.warn(mw, _("Couldn't save clip"), error)
                return
            usage.used("record")
            if mw._shut_down:
                return
            mw.playctl.select(meta.id)

            def reveal():   # once the grid has laid the new pad out
                pad = mw.pads.get(meta.id)
                if pad is not None:
                    mw._pads_scroll.ensureWidgetVisible(pad)
            QTimer.singleShot(0, mw._pads_scroll, reveal)   # not after the window's gone
        self.on_clip(data, name, done, picture)

    def on_downloaded(self, meta, data):
        """"Add as sound" (link bar / web search) finished: already decoded, stored and
        prepared."""
        mw = self.mw
        mw.audio[meta.id] = data
        usage.used("youtube")
        usage.step(mw.cfg, "added-sound")
        self.add_to_board(meta)
        self._added_toast(meta)
        self.check_library_limit([meta.id])

    def check_library_limit(self, ids: list[str], sources: dict[str, str] | None = None):
        """Load the dialog and its settings dependencies only if we need to ask."""
        mw = self.mw
        if not space.cap_bytes(mw.cfg):
            return
        new = [m for sid in ids if (m := mw.meta(sid)) and space.owned_size(m.file)]
        if not new or not space.over(mw.cfg):
            return
        from soundboard.features.sounds.library import libraryfull
        links = {m.id: sources[m.id] for m in new if sources and m.id in sources}
        libraryfull.after_add(mw, new, links)

    def _added_toast(self, meta: SoundMeta):
        """"Added …" with its length as the pad shows it (seek.fmt_len)."""
        name = html.escape(meta.name)
        if round(meta.duration, 1) < SHORT_S:
            text = _("Added “{name}” ({duration:.1f}s) to Sounds: right-click it there "
                     "to rename or set a hotkey.", name=name, duration=meta.duration)
        else:
            text = _("Added “{name}” ({time}) to Sounds: right-click it there "
                     "to rename or set a hotkey.", name=name, time=fmt_time(round(meta.duration)))
        self.mw.toast(text, "ok")

    def on_reorder(self, sid, target):
        mw = self.mw
        m = mw.meta(sid)
        if not m:
            return
        if mw.cfg.pad_sort != "custom":   # the drop index is into the sorted pads
            mw.toast(_("The pads are sorted {how}: pick “My order” (the ⇣ button by the "
                         "search box) to drag them into place.",
                         how=mw.padctl._sort_names()[mw.cfg.pad_sort]))
            return
        mw.cfg.sounds.remove(m)
        mw.cfg.sounds.insert(min(target, len(mw.cfg.sounds)), m)
        mw._save_now()
        mw._rebuild_pads()

    def rename_sound(self, sid: str, new: str | None = None):
        """F2 on a pad (and the pad menu's Rename): just the name, without the Edit
        window."""
        mw = self.mw
        m = mw.meta(sid)
        if m is None:
            return
        if new is None:
            new = modalframe.ask_text(mw, _("Rename sound"), _("New name:"), m.name,
                                      verb=_("Rename"), max_len=library.SOUND_NAME_MAX)
            if new is None:
                return
        typed = library.one_line(new)
        new = typed[:library.SOUND_NAME_MAX].strip()
        if not new:   # an empty box (or only spaces) did nothing and said nothing
            mw.toast(_("Type a name first."), "warn")
            return
        if new == m.name:
            return
        m.name = new
        if sid in mw.pads:
            mw.pads[sid].update()
        if mw.current == sid:
            mw._set_np_name(new)
        mw._save_now()
        if len(typed) > len(new):
            mw.toast(_("Names can be up to {n} characters, so it's “{name}”.",
                       n=library.SOUND_NAME_MAX, name=html.escape(new)), "warn")
        elif any(o is not m and o.name.lower() == new.lower() for o in mw.cfg.sounds):
            # allowed (two takes of one clip), but two pads called the same are easy to mix up
            mw.toast(_("✓ Renamed to “{new}”. Another sound has that name too.",
                       new=html.escape(new)), "ok")
        else:
            mw.toast(_("✓ Renamed to “{new}”", new=html.escape(new)), "ok")
