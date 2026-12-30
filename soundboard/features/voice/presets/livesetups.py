"""My voice combos in Live controls: a voice setup (soundboard.voices.voicesetups) on every
sound, on the radio or on the programs the Apps tab sends.

Its voice changer part is live, so it's on at once. Its AI voice takes a while:

- the radio and programs are held back (silence) while the AI voice's helper starts,
  then go on in the new voice (soundboard.voices.livesetup.StreamVoice);
- a sound is made again in the AI voice before it plays (its own effects kept, a
  render cached like Edit sound's: renderworker), one sound at a time. A sound that
  was playing pauses meanwhile and goes on from the same place.

Its language (speaking another language) is the Voice tab's translation, run on what
plays (livesetup.Lang), and takes a while too:

- the radio and programs are heard as they play and said again in that language, in
  the setup's AI voice or the language's computer voice, a few seconds behind;
- a sound is made in that language first (what's said in it, translated and said
  again where it was said), in the background, the way the AI voice's is.

A setup with an AI voice or a language asks first ("this may take a while"). Then Live
controls (and a card, when it's shut) shows how far it is with a Cancel, which puts
back what was on before. Nothing here is saved: like the rest of Live controls, it's
for now.
"""
from __future__ import annotations

import dataclasses
import hashlib
import html
import json
import logging
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, Signal

from soundboard.ui.window.taboff import VoiceLoading, require_voice
from soundboard.core.diagnostics import errors
from soundboard.core import langnames
from soundboard.core.reports import usage
from soundboard.voices import livesetup, voicesetups
from engine.dsp import renderworker, soundfx
from soundboard.sounds import library
from soundboard.i18n import _
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.kit import worker
from soundboard.ui.window.controller import Controller
from soundboard.features.voice.presets import combolook

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow
    from soundboard.features.effects.speedpitch import SpeedPitchButton

log = logging.getLogger(__name__)

TABS = ("sounds", "radio", "apps")
POLL_MS = 250   # while a stream's AI voice gets ready: is it yet?
TOAST_KEY = "live-setup-ai"


class LiveSetups(Controller):
    """MainWindow.livesetups: the setup on each of the three Live controls."""

    _event = Signal(str, dict)             # (tab, helper event) from its threads
    _progress = Signal(int, float)         # (job gen, 0..1) from the render thread
    _rendered = Signal(int, str, object, str)   # (gen, sid, data or None, error)

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.names = {t: "" for t in TABS}   # the setup on each, "" = none
        self._before = dict(self.names)      # what Cancel puts back
        self._asked: dict[str, object] = {}  # each one's newest pick (pick)
        self._ai_said = ""                   # the AI voice's last error (toasted once)
        self._ai: dict | None = None         # the sounds' AI voice
        self._lang: livesetup.Lang | None = None   # the sounds' language
        self._ready: dict[tuple[str, str], object] = {}   # (sid, fx key) -> rendered
        self._jobs: list[tuple[str, float | None]] = []   # (sid, resume at) to render
        self._job: tuple[int, str, float | None] | None = None   # (gen, sid, resume at)
        self._auto_only: set[str] = set()   # renders started just for Autoplay
        self._gen = 0
        self._ai_playing: set[str] = set()   # sounds playing in the AI voice now
        self._from_pick = False   # the jobs are for a setup just picked (Cancel: undo it)
        self._shown_pct = -1
        self._event.connect(self._on_event)
        self._progress.connect(self._on_progress)
        self._rendered.connect(self._on_rendered)
        self._poll = QTimer(self)
        self._poll.setInterval(POLL_MS)
        self._poll.timeout.connect(self._check_streams)
        for tab in TABS:
            self.hook(tab, self.button(tab))

    def hook(self, tab: str, b: SpeedPitchButton | None):
        """Wire `tab`'s Live controls button to its voice combos. Radio and Apps are made
        after this (TabControl.LAZY, or switched on again later), so their new tab calls
        this itself (WindowTabs._make_tab, _make_radio)."""
        if b is None:
            return
        b.opening.connect(lambda t=tab: self.refresh(t))
        b.setup_picked.connect(lambda name, t=tab: self.pick(t, name))
        b.setup_cancelled.connect(lambda t=tab: self.cancel(t))

    # ------------------------------------------------------------ the list
    def button(self, tab: str) -> SpeedPitchButton | None:
        mw = self.mw
        if tab == "sounds":
            return getattr(mw, "speed_btn", None)
        owner = getattr(mw, "radio" if tab == "radio" else "apps", None)
        return getattr(owner, "fx_btn", None)

    def setups(self) -> dict[str, dict]:
        """The saved voice combos, read again each time (a new one saved on the Voice tab
        shows, as does one saved by the Voice tab's own copy)."""
        return dict(voicesetups.Store().setups)

    def refresh(self, tab: str):
        b = self.button(tab)
        if b is None:
            return
        setups = self.setups()
        voice = self.mw.voice
        icon = getattr(voice, "setup_icon", None)
        words = getattr(voice, "setup_words", None)
        if isinstance(voice, VoiceLoading):   # not made yet, and not made for this: only
            ai_voices, langs = combolook.lists_for(setups.values())   # what they show
            icon = partial(combolook.icon, ai_voices=ai_voices)
            words = partial(combolook.words, langs=langs)
        items = []
        for name, setup in setups.items():
            try:
                pic = icon(setup) if icon is not None else None
                tip = words(setup) if words is not None else ""
            except Exception:  # noqa: BLE001 - only a picture or a tip
                log.debug("setup %r: no icon / words", name, exc_info=True)
                pic, tip = None, ""
            items.append((name, pic, tip))
        b.set_setups(items, self.names[tab])

    # ------------------------------------------------------------ picking one
    def pick(self, tab: str, name: str, ask: bool = True):
        setup = self.setups().get(name) if name else None
        if name and setup is None:
            self.refresh(tab)   # deleted on the Voice tab meanwhile
            return
        asked = self._asked[tab] = object()
        # its language is run with the Voice tab's downloads and settings. Not made yet: a
        # piece at a time, then this pick goes on, unless another came after it
        def go():
            if asked is self._asked[tab]:
                self._pick(tab, name, ask)
        if not (livesetup.lang_of(setup) and self.mw.tabctl.when_made("voice", go)):
            go()

    def _pick(self, tab: str, name: str, ask: bool):
        setup = self.setups().get(name) if name else None
        if name and setup is None:
            self.refresh(tab)   # (deleted while the Voice tab was made)
            return
        module = None
        has_ai = livesetup.ai_of(setup) is not None
        if has_ai:
            module = livesetup.ai_module()
        lang, lang_name = self.lang_for(setup)
        if ((module is not None or lang is not None) and ask
                and not self.ask(tab, name, lang)):
            usage.used("live-setup-said-no")
            return   # No: what was on stays on
        if has_ai and module is None:
            self.mw.toast(_("The AI voices add-on isn't installed, so only the voice "
                            "changer part of “{name}” is on.", name=html.escape(name)),
                          "warn")
        if lang_name and lang is None:
            self.mw.toast(_("“{name}” speaks {language}, which needs speech recognition "
                            "and the {language} download (Voice tab, Speak another "
                            "language). The rest of it is on.", name=html.escape(name),
                            language=html.escape(lang_name)), "warn")
        self._before[tab] = self.names[tab]
        if name and ask:   # their pick (not a cancel putting the old one back)
            usage.used(f"live-setup-{tab}")
            if lang is not None:
                usage.used("live-setup-language")
        try:
            self._apply(tab, setup, module, lang)
        except RuntimeError as e:
            why = html.escape(errors.plain(e))
            self.mw.toast(_("Couldn't start translating: {why}", why=why)
                          if module is None else _("Couldn't start the AI voice: {why}",
                                                   why=why), "error")
            self._apply(tab, setup, None, None)
        self.names[tab] = name
        b = self.button(tab)
        if b is not None:
            b.set_setup(name)

    def lang_for(self, setup: dict | None) -> tuple[livesetup.Lang | None, str]:
        """The setup's language ready to run, and its name ("" when it has none). The
        Lang is None when it can't run here: speech recognition or the language's
        download is missing (the Voice tab's Speak another language has both)."""
        code = livesetup.lang_of(setup)
        if not code:
            return None, ""
        speech = getattr(require_voice(self.mw), "speech", None)
        m = next((x for x in getattr(speech, "langs", ()) if x.language == code), None)
        name = langnames.of(m) if m is not None else langnames.name(code, code)
        live = getattr(speech, "module", None)
        if speech is None or m is None or live is None or not live.installed or (
                not m.installed):
            return None, name
        return livesetup.Lang(code, name, live,
                              tuple(livesetup.lang_args(speech.s.get("model", ""), m)),
                              speech._voice_for(m), speech.ctl.tts), name

    def ask(self, tab: str, name: str, lang: livesetup.Lang | None = None) -> bool:
        """A setup with an AI voice or a language takes a while: say so, Yes or No
        first."""
        return modalframe.confirm(self.mw, _("Use “{name}”?", name=name),
                                  self.ask_words(tab, name, lang), _("Use it"))

    def ask_words(self, tab: str, name: str, lang: livesetup.Lang | None = None) -> str:
        """What `ask` says: why this setup takes a while on `tab`."""
        if lang is not None:
            text = {
                "sounds": _("“{name}” speaks {language}, so this may take a while. Each "
                            "sound is put into {language} first, in the background, and "
                            "plays when it's ready.", name=name, language=lang.name),
                "radio": _("“{name}” speaks {language}, so this may take a while. The "
                           "radio goes quiet while the translation starts, then you hear "
                           "it in {language}, a few seconds behind.", name=name,
                           language=lang.name),
                "apps": _("“{name}” speaks {language}, so this may take a while. Your "
                          "programs go quiet while the translation starts, then you hear "
                          "them in {language}, a few seconds behind.", name=name,
                          language=lang.name),
            }[tab]
        else:
            text = {
                "sounds": _("“{name}” has an AI voice, so this may take a while. Each sound "
                            "is made in that voice first, in the background, and plays "
                            "when it's ready.", name=name),
                "radio": _("“{name}” has an AI voice, so this may take a while. The radio "
                           "goes quiet until the AI voice is ready, then carries on in it.",
                           name=name),
                "apps": _("“{name}” has an AI voice, so this may take a while. Your "
                          "programs go quiet until the AI voice is ready, then carry on "
                          "in it.", name=name),
            }[tab]
        return text

    def _apply(self, tab: str, setup: dict | None, module, lang=None):
        eng = self.mw.engine
        if tab == "sounds":
            eng.set_sound_voice(livesetup.chain_spec(setup))
            self._set_sound_ai(livesetup.ai_of(setup) if module is not None else None, lang)
        elif tab == "radio":
            sv = eng.radio_voice
            if sv is None and setup:
                sv = eng.radio_voice = livesetup.StreamVoice(
                    lambda ev: self._event.emit("radio", ev))
            if sv is not None:
                sv.set_setup(setup, module, lang)
        else:
            eng.set_apps_setup(setup, module, lambda: livesetup.StreamVoice(
                lambda ev: self._event.emit("apps", ev)), lang)
        self._check_streams()

    def cancel(self, tab: str):
        """Cancel while its AI voice gets ready: what was on before comes back (a sound
        pressed while the setup was already on just doesn't play)."""
        usage.used("live-setup-cancel")
        if tab == "sounds":
            undo = self._from_pick
            self._stop_jobs(resume=True)
            if not undo:
                return
        self.pick(tab, self._before.get(tab, ""), ask=False)
        self._before[tab] = self.names[tab]

    # ------------------------------------------------------------ the radio, programs
    def _waiting(self, tab: str) -> str:
        """What the stream waits for: "ai", "lang" (livesetup.StreamVoice.starting), ""."""
        eng = self.mw.engine
        if tab == "radio":
            return eng.radio_voice.starting if eng.radio_voice is not None else ""
        return eng.apps_starting() if tab == "apps" else ""

    def _check_streams(self):
        busy = False
        for tab in ("radio", "apps"):
            b = self.button(tab)
            w = self._waiting(tab)
            busy = busy or bool(w)
            if b is not None:
                b.set_busy(_("Getting the AI voice ready…") if w == "ai"
                           else _("Starting the translation…") if w == "lang" else "")
        if busy and not self._poll.isActive():
            self._poll.start()
        elif not busy:
            self._poll.stop()

    def _on_event(self, tab: str, ev: dict):
        t, text = ev.get("type"), str(ev.get("text") or "")
        if ev.get("part") == "language":
            if t in ("error", "tts_error") or (t == "stopped" and text):
                self.mw.toast(_("Couldn't translate: {why}", why=html.escape(text or "?")),
                              "error")
        elif t == "error" and text:
            self._ai_said = text
            self.mw.toast(_("Couldn't start the AI voice: {why}",
                            why=html.escape(text)), "error")
        elif t == "stopped" and text and text != self._ai_said:
            # it crashed without a word (its log's last line is the reason); an error
            # it sent is toasted above already
            self.mw.toast(_("The AI voice stopped: {why}", why=html.escape(text)), "error")
        if t == "stopped":
            self._ai_said = ""
        self._check_streams()

    # ------------------------------------------------------------ sounds
    def _set_sound_ai(self, ai: dict | None, lang: livesetup.Lang | None = None):
        if ai == self._ai and lang == self._lang:
            return
        self._stop_jobs(resume=False)
        self._ai, self._lang = ai, lang
        self._ready.clear()
        playing = self._board_playing()
        if ai is None and lang is None:   # off: what's playing in it goes back to plain
            for sid, frac in playing:
                if sid in self._ai_playing:
                    self._replay(sid, frac, self.mw.audio.get(sid))
            self._ai_playing.clear()
            return
        for sid, frac in playing:   # each waits, made again in the AI voice
            self.mw.engine.set_paused(sid, True)
            self._jobs.append((sid, frac))
        self._from_pick = bool(self._jobs)
        self._next_job()

    def _board_playing(self) -> list[tuple[str, float]]:
        mw = self.mw
        return [(sid, frac) for sid, (frac, paused) in mw.engine.playing().items()
                if sid in mw._meta and not paused]

    def _fx(self, sid: str) -> dict | None:
        m = self.mw.meta(sid)
        return None if m is None else livesetup.sound_fx(m.fx, {"ai": self._ai})

    def _key(self, sid: str) -> str | None:
        """The name of `sid`'s version for the setup on the sounds (None: none needed)."""
        if self._lang is None:
            fx = self._fx(sid)
            return None if fx is None else soundfx.key(fx)
        m = self.mw.meta(sid)
        if m is None:
            return None
        lang = self._lang
        made = json.dumps([soundfx.key(m.fx), lang.code, lang.voice, self._ai],
                          sort_keys=True)
        return "lang-" + hashlib.sha1(made.encode()).hexdigest()[:16]

    def auto_status(self, sid: str) -> str:
        """Autoplay waits for its render, then plays it with its own rules."""
        if sid not in self._auto_only:
            return "cancelled"
        k = self._key(sid)
        return "ready" if k is not None and (sid, k) in self._ready else "making"

    def has(self, sid: str) -> bool:
        """for_play would answer now: nothing has to be made first."""
        if self._ai is None and self._lang is None:
            return True
        k = self._key(sid)
        return k is None or (sid, k) in self._ready or (
            self._lang is None and library.cache_path(sid, k).exists())

    def for_play(self, sid: str, data, *, auto: bool = False):
        """What PlaybackControl plays for `sid`: its audio, or the setup's version (in
        the AI voice, in its language). None: that's being made first, and it plays
        when it's ready."""
        if (self._ai is None and self._lang is None) or data is None:
            return data
        k = self._key(sid)
        if k is None:
            return data
        if not auto:   # a manual press takes over a pending autoplay render
            self._auto_only.discard(sid)
        key = (sid, k)
        got = self._ready.get(key)
        if got is None and self._lang is None:   # (a language's stays in memory)
            got = library.load_cached(sid, key[1])
            if got is not None:
                self._ready[key] = got
        if got is not None:
            self._ai_playing.add(sid)
            return got
        if not any(s == sid for s, _f in self._jobs) and (
                self._job is None or self._job[1] != sid):
            if auto:
                self._auto_only.add(sid)
            self._jobs.append((sid, None))
            self._next_job()
        return None

    def _next_job(self):
        if self._job is not None or not self._jobs:
            if self._job is None:
                self._show_busy(None)
                self._from_pick = False
            return
        sid, at = self._jobs.pop(0)
        m = self.mw.meta(sid)
        lang, ai = self._lang, self._ai
        fx = self._fx(sid) if lang is None else m.fx if m is not None else None
        if m is None or (fx is None and lang is None):
            self._auto_only.discard(sid)
            self._next_job()
            return
        self._gen += 1
        gen = self._gen
        self._job = (gen, sid, at)
        meta = dataclasses.replace(m, fx=fx)
        key = soundfx.key(fx)
        self._show_busy(0.0)

        def cancel():
            return self._gen != gen

        def progress(frac: float):   # (the render thread)
            self._progress.emit(gen, float(frac))

        def run():
            try:
                if lang is not None:   # its own effects on, then said in the language
                    plain = library.load_sound(meta, cancel=cancel)
                    said = livesetup.translate_sound(plain, lang, ai, cancel, progress)
                    return gen, sid, library.to_int16(said), ""
                data = None
                if renderworker.enabled:
                    try:   # out of the app's process: no stutter, no lag
                        renderworker.render(meta, cancel, progress)
                        data = library.load_cached(sid, key)
                    except renderworker.Unavailable as e:
                        log.info("AI voice for %s in the app: %s", sid, e)
                if data is None:
                    data = library.load_sound(meta, cancel=cancel, progress=progress)
            except library.Cancelled:
                return worker.SKIP
            return gen, sid, data, ""

        def failed(e):
            return gen, sid, None, errors.plain(e)
        worker.run(run, self._rendered, "live-setup-ai", error=failed, owner=self.mw)

    def _show_busy(self, frac: float | None):
        b = self.button("sounds")
        if b is None:
            return
        job = self._job
        m = self.mw.meta(job[1]) if job is not None else None
        if frac is None or m is None:
            b.set_busy("")
            if self._shown_pct >= 0:
                self.mw.unsay(TOAST_KEY)
            self._shown_pct = -1
            return
        pct = int(frac * 100)
        text = (_("Putting “{name}” into {language}… {pct}%", name=m.name,
                  language=self._lang.name, pct=pct) if self._lang is not None
                else _("Putting the AI voice on “{name}”… {pct}%", name=m.name, pct=pct))
        b.set_busy(text, frac)
        # the pop-up may be shut: a card says it too, with the same Cancel
        if pct // 5 != self._shown_pct // 5 or self._shown_pct < 0:
            self._shown_pct = pct
            self.mw.toast(html.escape(text), "busy", 0, key=TOAST_KEY,
                          action=(_("Cancel"), lambda: self.cancel("sounds")))

    def _on_progress(self, gen: int, frac: float):
        if self._job is not None and self._job[0] == gen:
            self._show_busy(min(1.0, max(0.0, frac)))

    def _on_rendered(self, gen: int, sid: str, data, err: str):
        job = self._job
        if job is None or job[0] != gen:
            return   # cancelled meanwhile
        self._job = None
        auto = sid in self._auto_only
        at = job[2]
        if data is None:
            self._auto_only.discard(sid)
            m = self.mw.meta(sid)
            name, why = html.escape(m.name if m else sid), html.escape(err or "?")
            self.mw.toast(_("Couldn't put “{name}” into {language}: {why}", name=name,
                            language=html.escape(self._lang.name), why=why)
                          if self._lang is not None
                          else _("Couldn't put the AI voice on “{name}”: {why}", name=name,
                                 why=why), "error")
            if at is not None:
                self.mw.engine.set_paused(sid, False)   # it goes on as it was
        else:
            k = self._key(sid)
            if k is not None:
                self._ready[(sid, k)] = data
            m = self.mw.meta(sid)
            if m is not None:   # the busy card turns into this one
                self.mw.toast(_("✓ “{name}” is ready to play", name=html.escape(m.name)),
                              "ok", key=TOAST_KEY)
                self._shown_pct = -1
            if at is not None:
                self._replay(sid, at, data)
                self._ai_playing.add(sid)
            elif not auto:
                self.mw.playctl.play(sid, now=True)
        self._next_job()

    def _replay(self, sid: str, frac: float, data):
        """Play `sid` again from `frac` of the way in, with `data` (same length)."""
        mw = self.mw
        m = mw.meta(sid)
        if m is None or data is None:
            return
        mw.engine.stop(sid)
        mw.engine.play(sid, data, mw.gain_for(m), mon_gain=mw.gain_for(m, m.headphone_volume),
                       loop=m.loop or mw.playctl.repeats(sid),
                       mode="overlap",
                       only=("main", "obs") if m.only_them else None)
        mw.engine.seek(sid, frac)

    def _stop_jobs(self, resume: bool):
        """Stop making AI versions; `resume`: the sounds waiting for them go on."""
        waiting = [(s, a) for s, a in self._jobs if a is not None]
        if self._job is not None and self._job[2] is not None:
            waiting.append((self._job[1], self._job[2]))
        self._auto_only.clear()
        self._jobs.clear()
        self._job = None
        self._gen += 1
        self._show_busy(None)
        if resume:
            for sid, _at in waiting:
                self.mw.engine.set_paused(sid, False)

    def shutdown(self):
        self._stop_jobs(resume=False)
        self._poll.stop()
        eng = self.mw.engine
        if eng.radio_voice is not None:
            eng.radio_voice.shutdown()
        eng.set_apps_setup(None)
