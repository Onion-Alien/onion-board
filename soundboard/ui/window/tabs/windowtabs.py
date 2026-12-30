"""Making the main window's tabs (Radio, Voice, Apps, Triggers, Store) or their stand-ins when
switched off, and what they call back: the Store's links and samples, sharing a voice,
the Onion Watch add-on."""
from __future__ import annotations

import html
import logging
from typing import TYPE_CHECKING, Any, Literal, overload

from PySide6.QtCore import QTimer

from soundboard.ui.kit.appearance import theme
from soundboard.core.community import achievements
from soundboard.online.network import net
from soundboard.core.reports import usage
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.layout.steps import finish
from soundboard.ui.rail.tabinfo import TAB_INDEX, TABS
from soundboard.ui.window import taboff
from soundboard.sounds.linkids import PLAY_ID as LINK_ID
from soundboard.ui.kit.widgets import Meter
from soundboard.i18n import _

from soundboard.ui.window.windowparts import WindowParts

if TYPE_CHECKING:
    from soundboard.features.apps.appspanel import AppsTab
    from soundboard.features.autoplay.tab import AutoplayTab
    from soundboard.features.store.storetab import StoreTab
    from soundboard.features.triggers.triggerstab import TriggersTab
    from soundboard.features.voice.voicepanel import VoicePanel

log = logging.getLogger("soundboard.ui.window.mainwindow")


class WindowTabs(WindowParts):
    """MainWindow's tabs and their hooks (a mixin)."""

    def _home_tab(self, key: str, tab):
        """Put a LAZY tab being made, hidden, where it'll be shown (not the page shown:
        it stays hidden). Begun there, while it's still empty: its widgets are styled
        as they're made. Put there made, Qt styled the whole tab at once (~50 ms)."""
        if tab.parentWidget() is not None:
            return
        old = getattr(self, key, None)   # (none yet while the window's being built)
        if key == "radio":
            tab.hide()
            self.radio_page.addWidget(tab)
        elif old is not None and (here := old.parentWidget()) is not None:
            tab.hide()
            tab.setParent(here)

    def _new_tab(self, key: str):
        """The Radio, Apps, Voice, Store, Pocket, Autoplay or Up next tab, bare (not wired to the
        window yet), made a piece at a time: a generator that yields between pieces and
        returns the tab (TabControl.load_tab drives it a few pieces a frame)."""
        if key == "radio":
            from soundboard.features.radio.radiopanel import RadioTab
            yield
            tab: Any = RadioTab(self.engine, self.cfg, self._save_later, Meter, steps=True)
        elif key == "apps":
            from soundboard.features.apps.appspanel import AppsTab
            yield
            tab = AppsTab(self.engine, self.cfg, self._save_later, Meter, steps=True)
        elif key == "voice":
            from soundboard.features.voice.voicepanel import VoicePanel
            yield
            tab = VoicePanel(self.engine, self.cfg.voice_fx, self.cfg.speech,
                             chain=self.voice_chain, steps=True)
        elif key == "pocket":
            from soundboard.features.pocket.pockettab import PocketTab
            yield
            # (self is the MainWindow this mixin makes)
            tab = PocketTab(self, steps=True)  # pyright: ignore[reportArgumentType]
        elif key == "autoplay":
            from soundboard.features.autoplay.tab import AutoplayTab
            yield
            tab = AutoplayTab(self, steps=True)
        elif key == "upnext":
            from soundboard.features.upnext.tab import UpNextTab
            yield
            tab = UpNextTab(self, steps=True)
        else:
            from soundboard.features.store.storetab import StoreTab
            yield
            tab = StoreTab(self.cfg, lambda path: self.impctl.import_files([path]),
                           self._store_sample, lambda: self.setctl.show_settings("privacy"),
                           self._save_later, self._store_link, self._voice_hooks(),
                           self._store_link_state, self.linkbar.play_audio, steps=True,
                           overlays=self._overlay_hooks())
        self._home_tab(key, tab)
        yield from tab.build_steps
        del tab.build_steps
        return tab

    def _made_tab(self, key: str) -> Any:
        """The `key` tab made ahead in steps (TabControl.load_tab), or made now."""
        made = self.tabctl.made.pop(key, None)
        return made if made is not None else finish(self._new_tab(key))

    def _make_radio(self, now: bool = False):
        """The Radio tab, or with Radio switched off in Settings > Privacy & security a
        panel saying so: then no directory, player or web view is made at all. (The
        same panel stands in, hidden, while the tab is switched off in Settings > Tabs.)
        Switched on, it's only made when first opened (or `now`): until then a
        taboff.TabLoading stands in."""
        if net.allowed("radio") and self.tabctl.tab_on("radio") and not now:
            r = taboff.TabLoading("radio")
        elif net.allowed("radio") and self.tabctl.tab_on("radio"):
            r = self._made_tab("radio")
            r.clip_ready.connect(self.soundctl.on_clip)
            self._hook_live_setups("radio", r)
        else:
            r = taboff.RadioOff()
            r.open_settings.connect(lambda: self.setctl.show_settings("privacy"))
        r.active_changed.connect(self.tabctl._radio_live)
        if self.radio_page.indexOf(r) < 0:   # (one made ahead is in already, hidden)
            self.radio_page.addWidget(r)
        self.radio_page.setCurrentWidget(r)
        return r

    @overload
    def _make_tab(self, key: Literal["voice"],
                  now: bool = False) -> VoicePanel | taboff.VoiceOff | taboff.VoiceLoading: ...

    @overload
    def _make_tab(self, key: Literal["apps"], now: bool = False) -> AppsTab | taboff.TabOff: ...

    @overload
    def _make_tab(self, key: Literal["triggers"],
                  now: bool = False) -> TriggersTab | taboff.TabOff: ...

    @overload
    def _make_tab(self, key: Literal["store"], now: bool = False) -> StoreTab | taboff.TabOff: ...

    @overload
    def _make_tab(self, key: str, now: bool = False) -> (VoicePanel | AppsTab | TriggersTab
                                                         | StoreTab | AutoplayTab
                                                         | taboff.TabOff): ...

    def _make_tab(self, key: str, now: bool = False):
        """The Apps, Triggers, Voice, Store, Pocket, Autoplay or Up next tab, wired to the
        window; or, switched off in Settings > Tabs, its stand-in (nothing of the tab is made
        or loaded).
        Apps, Store, Voice, Pocket, Autoplay and Up next are only made when first opened (or `now`):
        until then a taboff.TabLoading stands in (TabControl.LAZY)."""
        enabled = self.tabctl.tab_on(key)
        if not enabled:
            self.tab_info.pop(key, None)
        elif key in ("autoplay", "upnext"):
            self.tab_info[key] = TABS[TAB_INDEX[key]]
        if not enabled or (key in self.tabctl.LAZY and not now):
            if key == "voice":
                # Sound effects use add-ons even with Voice off or still unopened.
                from soundboard.addons import modules
                modules.load_effects(modules.discover())
                return taboff.VoiceLoading(key) if enabled else taboff.VoiceOff()
            return taboff.TabLoading(key) if enabled else taboff.TabOff()
        if key == "autoplay":
            from soundboard.features.autoplay.wording import stop_message
            from soundboard.ui.window.tabs.livedot import set_tab_live

            auto = self._made_tab(key)
            auto.to_triggers.connect(lambda: self.tabs.setCurrentIndex(TAB_INDEX["triggers"]))

            def update_autoplay():
                set_tab_live(self.tabs, TAB_INDEX[key], bool(auto.run.running()),
                             _("Autoplay is on"), key)
                self.playctl._update_chips(self.engine.playing())
                if self.playctl._auto_put:   # (its next sound may have changed)
                    self.playctl._auto_put()
                self.playctl.tell_up_next()

            auto.run.changed.connect(update_autoplay)
            auto.run.note.connect(lambda text: self.toast(html.escape(stop_message(text)), "warn"))
            auto.run.ticked.connect(lambda: self.playctl._auto_put and self.playctl._auto_put())
            return auto
        if key == "voice":
            v = self._made_tab(key)
            v.fx_changed.connect(self._voice_fx_changed)
            v.speech_changed.connect(self._speech_changed)
            v.clip_ready.connect(self.soundctl.on_clip)
            v.fx.hotkey_asked.connect(self.hkctl.set_voice_hotkey)
            v.share_asked.connect(self.share_voice)
            from soundboard.features.apps.clipshelf import ClipShelf
            recs = ClipShelf(self.engine, self.cfg, v, voice=True)
            recs.add_to_sounds.connect(self.soundctl.on_clip)
            recs.size_changed.connect(self._save_later)
            v.add_recordings(recs)
            v.bar.record_button.clicked.connect(
                lambda: self.soundctl.record_dialog(quick=True))
            v.fx.hotkey_cleared.connect(lambda n: self.hkctl.set_voice_hotkey(n, ""))
            v.ai.hotkey_asked.connect(self.hkctl.set_ai_voice_hotkey)
            v.ai.hotkey_cleared.connect(lambda i: self.hkctl.set_ai_voice_hotkey(i, ""))
            v.ai.keys = {n[3:]: c for n, c in self.cfg.voice_hotkeys.items()
                         if n.startswith("ai:") and c}   # (hotkeycontrol.AI_KEY)
            v.ai.voices_changed.connect(lambda: any(
                n.startswith("ai:") for n in self.cfg.voice_hotkeys)
                and self.hkctl.register_hotkeys())
            v.set_light(self.light_voice_on())
            v.light_changed.connect(self.set_light_voice)
            v.fx.renamed.connect(self.hkctl.voice_renamed)
            v.fx.keys = dict(self.cfg.voice_hotkeys)
            v.board_sounds = lambda: self.cfg.sounds   # the Background's "from my board"
            v.board_changed()
            v.room_changed.connect(self.fitctl.voice_room_changed)
            v.live_tabs_changed.connect(self.fitctl.voice_room_changed)
            v.live_tabs_changed.connect(self.netctl._net_follow)
        elif key == "apps":
            v = self._made_tab("apps")
            v.clip_ready.connect(self.soundctl.on_clip)
            self.tab_info["apps"] = v.info
            self._hook_live_setups("apps", v)
        elif key in ("pocket", "store", "upnext"):
            # (Pocket, Up next: nothing live on them, no live dot)
            return self._made_tab(key)
        else:
            # the Onion Watch add-on, or Hoot and its download button until it's
            # installed; loaded by load_triggers
            from soundboard.features.triggers.triggershost import BoardHost
            from soundboard.features.triggers.triggerstab import TriggersTab
            v = TriggersTab(BoardHost(self), defer=True)
        v.active_changed.connect(lambda on, k=key: self.tabctl._tab_live(k, on))
        return v

    def _hook_live_setups(self, key: str, tab):
        """My voice combos in a Radio or Apps tab made after the window (LiveSetups wires
        the ones there when it's made)."""
        live = getattr(self, "livesetups", None)
        if live is not None:
            live.hook(key, getattr(tab, "fx_btn", None))

    def _voice_hooks(self):
        """What the Store's Voices use of the Voice tab (its lists of your voices)."""
        from soundboard.features.store.storevoices import VoiceHooks
        return VoiceHooks(lambda: (
            self.voice if type(getattr(self, "voice", None)).__name__ == "VoicePanel" else None))

    def _overlay_hooks(self):
        """What the Store's Overlays use of the in-game overlay."""
        from soundboard.features.sounds.overlays.overlaystore import OverlayHooks
        return OverlayHooks(self)  # pyright: ignore[reportArgumentType]

    def share_voice(self, pick: str = ""):
        """The Voice tab's "Share to the store…": the Share a voice window on that voice."""
        import html

        from soundboard.online.network import net
        from soundboard.online.services import store
        from soundboard.features.store.storevoices import open_share
        if not net.allowed(store.FEATURE):
            busy.toast(self, html.escape(net.off_message(store.FEATURE)), "error")
            return
        new = not getattr(self.cfg, "store_id", "")
        install = store.install_id(self.cfg)
        if new:
            self._save_later()
        open_share(self, install, self._voice_hooks(), pick)

    def _store_link(self, url: str, name: str, kind: str):
        """A shared link in the Store tab: played now ("now"), played after what's
        playing ("play") or added, downloaded from its site the way a pasted link is (the
        download bar shows how far it is). "pause" (or resume) and "stop" are for it
        while the player has it."""
        if kind in ("pause", "stop"):
            if self._store_link_state(url) in ("playing", "paused"):
                if kind == "stop":
                    self.playctl._stop_sound(LINK_ID)
                else:
                    st = self.engine.state(LINK_ID)
                    self.engine.set_paused(LINK_ID, not (st and st[1]))
                self.tickctl._wake()
            return
        self.linkbar.open(url, name)
        if kind == "now":
            self.linkbar.play_now(solo=True)   # as a pad's press: the sounds playing stop
        elif kind == "play":
            self.linkbar.play_once()
        else:
            self.linkbar.add()

    def _store_link_state(self, url: str) -> str:
        """A Store card's link in the player: "playing", "paused", "loading" (its Play's
        download runs) or ""."""
        lb = self.linkbar
        if lb.playing_url == url and (st := self.engine.state(LINK_ID)) is not None:
            return "paused" if st[1] else "playing"
        return "loading" if lb._busy == "play" and lb._busy_url == url else ""

    def _store_sample(self, data, gain: float) -> bool:
        """The Store tab's "hear it first": to your headphones only (None stops it).
        False: no headphones to play it on."""
        from soundboard.features.store.storetab import PREVIEW as STORE_PREVIEW
        if data is None:
            self.engine.stop(STORE_PREVIEW)
            return True
        return self.engine.play(STORE_PREVIEW, data, gain, mode="restart",
                                preview=True) is not None

    def load_triggers(self):
        """Put the Onion Watch add-on into the Triggers tab (~0.4 s on the UI thread).
        At the start it's done while the window is built, behind the loading screen (it
        draws on its own thread), so opening the tab is instant; also when the tab is
        switched back on in Settings > Tabs. Runs once."""
        if not getattr(self.triggers, "pending", False) or self._shut_down:
            return
        self.triggers.load()
        if self.triggers.needs_nudge():
            self._nudge_triggers(self.tabs.indexOf(self.triggers))

    def _nudge_triggers(self, index: int):
        """Triggers were being watched before they moved into the Onion Watch add-on,
        which isn't installed: tint the tab and say so once, until the tab is opened."""
        icons.set_tab_icon(self.tabs, index, "triggers", "warn_text")
        QTimer.singleShot(0, self, lambda: self.say(
            _("<span style='color:{status}'>Your screen triggers now come from the free Onion "
              "Watch add-on: open the Triggers tab to get it.</span>",
              status=theme.status('warn')), "warn", 10000,
            action=(_("Open Triggers"), lambda: self.tabs.setCurrentWidget(self.triggers))))

        def seen(i: int):
            if self.tabs.widget(i) is self.triggers:
                self.tabs.currentChanged.disconnect(seen)
                self._nudge_seen = None
                self.triggers.nudged()
                icons.set_tab_icon(self.tabs, index, "triggers")
        if getattr(self, "_nudge_seen", None) is not None:   # the tab made again (Settings
            self.tabs.currentChanged.disconnect(self._nudge_seen)   # > Tabs): one hook
            self._nudge_seen = None
        if self.tabs.currentWidget() is self.triggers:
            self.triggers.nudged()
            icons.set_tab_icon(self.tabs, index, "triggers")
        else:
            self._nudge_seen = seen
            self.tabs.currentChanged.connect(seen)

    def _voice_fx_changed(self, spec: dict):
        if spec.get("enabled"):
            usage.voice_used("voice", str(spec.get("preset") or ""))
            achievements.add("voices", str(spec.get("preset") or ""))
            achievements.voice_picked(str(spec.get("preset") or ""))
        else:
            usage.voice_used("voice", "", on=False)
        self.set_option("voice_fx", spec)
        # off, a voice changer decides whether your mic still goes out: the switch says so
        # (tied to the button: a window closing meanwhile drops it)
        QTimer.singleShot(0, self.btn_air, lambda: self.set_sending(self.btn_air.isChecked()))
