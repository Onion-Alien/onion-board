"""Voice changer (features/voice/effects/voicefxpanel.py `VoiceFxPanel`): the voice tiles: rolling
a random voice, hearing one, the tiles themselves and where they go (grid or list, in groups,
favourites, search matches)."""
from __future__ import annotations

import copy
import html
import logging
import random
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import QWidget

from engine.dsp import voicefx
from engine.dsp.voicefx import critters
from engine.dsp.voicefx.layers import KEY as LAYERS
from soundboard.core.community import achievements
from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage
from soundboard.core.reports.usagenames import DL_FAILS
from soundboard.i18n import _
from soundboard.online.network import net
from soundboard.speech.ai import aipreview
from soundboard.ui.kit import busy, toast
from soundboard.ui.kit.visuals import icons
from soundboard.features.voice.ai.aivoicebrowser import HEAR, MAKING
from soundboard.features.effects.effectrow import on_top
from soundboard.features.voice.groupbar import no_match
from soundboard.features.voice.presets.voicetiles import (
    ALL,
    CUSTOM,
    FAVS,
    MAX_COLS,
    MINE,
    TILE_ART,
    VOICE_GROUPS,
    VoiceTile,
    fx_detail,
    voice_group,
)

if TYPE_CHECKING:
    from typing import Any

    _Base = QWidget
else:
    _Base = object

log = logging.getLogger(__name__)
TICK_MS = 100   # how often a voice waiting for its download looks again


class VoiceFxTiles(_Base):
    if TYPE_CHECKING:   # what VoiceFxPanel has that these use
        _custom: Any
        _state: Any
        _emit: Any
        _favs: Any
        _fit_width: Any
        open_tweak: Any
        begin_make: Any
        saved_icon: Any
        _group: Any
        _heads: Any
        _hearing: Any
        _waiting: Any
        _then: Any
        _detailed: Any
        _parent: Any
        _preset: Any
        _end_preview: Any
        _refresh: Any
        _sampled: Any
        _saved_tiles: Any
        _shown: Any
        _tile: Any
        _tile_cols: Any
        _tile_grid: Any
        _tile_menu: Any
        bar: Any
        btn_bin: Any
        btn_power: Any
        btn_sample: Any
        no_favs: Any
        no_match: Any
        pick: Any
        play_sample: Any
        random_tile: Any
        design_tile: Any
        rows: Any
        store: Any
        tiles: Any
        width: Any

    # ------------------------------------------------------------------ saved voices
    def offered(self, name: str) -> bool:
        """Is a voice shown (cards, Mix in a voice, Random voice, the remote's list)? Not
        one that needs a download (the animals) while voices can't be downloaded
        (Offline mode, or Settings > Privacy's switch): it would only make its made-up
        call. One that's on stays on."""
        if name == CUSTOM or net.allowed("voices"):
            return True
        if name in voicefx.PRESETS:
            return not voicefx.needs_download(voicefx.PRESETS[name])
        return not voicefx.needs_download(self.store.voices.get(name) or {})

    def _net_changed(self):
        """Offline mode / the voices switch flipped: the animals go or come back (one
        waiting for its download stays off)."""
        if self._waiting and not net.allowed("voices"):
            self.cancel_wait()
        self._place_tiles()

    def _roll_pool(self, on: str | None = None) -> list[str]:
        """The voices Random voice picks from: the cards shown, without your own mix
        and without the voice that's on now (`on`; None: the one that's on)."""
        if on is None:
            on = self._preset if self.btn_power.isChecked() else ""
        return [n for n in self._shown if n != CUSTOM and n != on]

    def roll(self, rng: random.Random | None = None) -> str:
        """Random voice: turn on one of the voices shown, never the one that's on (once
        its download is in: pick). Returns its name ("" when there's nothing to pick)."""
        pool = self._roll_pool()
        if not pool:
            return ""
        name = (rng or random.Random()).choice(pool)
        self.pick(name)
        return name

    # ------------------------------------------------------------------ downloads first
    @property
    def waiting(self) -> str:
        """The voice waiting for its download before it goes on ("" when none)."""
        return self._waiting

    def wait_for_download(self, name: str, effects: dict, then: Callable[[], object],
                          quiet: bool = False) -> bool:
        """A voice goes on only once the recordings it plays are downloaded (Cat, Farm,
        Fart, Drum kit...): before that it would play its made-up stand-ins. When some
        aren't in, this starts them and runs `then` once they are; True meanwhile (the
        caller turns nothing on). Its card shows how far it got, and nothing else
        changes: the voice that's on stays on. Only the newest wait counts (another
        voice picked, or the voice changer switched off, drops it: cancel_wait). A
        failed download turns nothing on and says why. `quiet`: no toast (start-up)."""
        kinds = voicefx.downloads(effects)
        if kinds and name == self._waiting:   # asked again while it waits: still waiting
            self._then = then
            return True
        self.cancel_wait()
        if not kinds or critters.state(kinds) == critters.READY:
            return False
        if not net.allowed("voices"):
            busy.toast(self._parent(), html.escape(_(
                "{voice} needs a one-time download, and downloading voices is switched "
                "off (Offline mode or Settings > Privacy).", voice=self._title(name))),
                "warn")
            return True
        for t, cfg in effects.items():
            cls = voicefx.REGISTRY.get(t)
            if cls is not None and cls.downloads(cfg):
                try:
                    cls.prepare(cfg)
                except Exception as ex:  # noqa: BLE001 - said below, as a failed download
                    log.warning("voice effect %r couldn't start its download: %s", t, ex)
        self._waiting, self._then = name, then
        if not quiet:
            busy.toast(self._parent(), html.escape(_("Downloading {voice}…",
                                                     voice=self._title(name))),
                       "busy", key="voice-download")
        self._show_wait(name, kinds)
        QTimer.singleShot(TICK_MS, self, lambda: self._wait_tick(name, kinds))
        return True

    def _title(self, name: str) -> str:
        return _("My own mix") if name in (CUSTOM, "") else voicefx.shown(name)

    def _wait_tick(self, name: str, kinds: list[str]):
        """The download, looked at again: the voice on once it's in, or why it failed."""
        if self._waiting != name:
            return
        st = critters.state(kinds)
        if st == critters.LOADING:
            self._show_wait(name, kinds)
            QTimer.singleShot(TICK_MS, self, lambda: self._wait_tick(name, kinds))
            return
        then = self._then
        self.cancel_wait()
        if st == critters.READY:
            if why := critters.backup_why(kinds):   # our site couldn't be reached properly
                usage.used_once(f"voice-sounds-backup-{why if why in DL_FAILS else 'other'}")
            then()
        else:
            busy.toast(self._parent(), html.escape(_(
                "Couldn't download {voice}: {error}. Your voice didn't change; pick it "
                "again to try again.", voice=self._title(name),
                error=critters.error(kinds).rstrip("."))), "warn")   # (its own full stop)

    def _show_wait(self, name: str, kinds: list[str]):
        tile = self._tile.get(name)
        if tile is not None:
            tile.set_progress(critters.progress(kinds))

    def cancel_wait(self):
        """Drop the voice waiting for its download: it won't go on when it's in (the
        download itself finishes, for next time)."""
        name, self._waiting, self._then = self._waiting, "", None
        if not name:
            return
        tile = self._tile.get(name)
        if tile is not None:
            tile.set_progress(None)
        toast.close(self._parent(), "voice-download")

    def effects_of(self, name: str) -> dict:
        """A voice's effects as the chain takes them ({type: {"on", setting...}}), without
        Clean up my mic (it's yours, not the voice's). Your own mix: as it is now."""
        if name in voicefx.PRESETS:
            return {t: {"on": True, **cfg} for t, cfg in voicefx.PRESETS[name].items()}
        if name in self.store.voices:
            fx = self.store.voices[name]
        elif name == self._preset or name == CUSTOM:
            fx = self._state()
        else:
            fx = self._custom
        out = {t: dict(cfg) for t, cfg in fx.items()
               if not on_top(t) and isinstance(cfg, dict) and cfg.get("on")}
        if isinstance(fx.get(LAYERS), dict):   # the voices mixed in on top, and the order
            out[LAYERS] = copy.deepcopy(fx[LAYERS])
        return out

    def hear(self, name: str, draft: dict | None = None):
        """Hear it: a short line in the voice `name`, in your headphones only. Made off
        the UI thread (the first one asks Windows' speech voice for the line)."""
        if self.play_sample is None or self._hearing:
            return
        usage.used("voice-hear")
        effects = self.effects_of(name) if draft is None else draft
        kinds = voicefx.downloads(effects)
        self._hearing = True
        self.btn_sample.setText(MAKING)
        for t, cfg in effects.items():   # its recordings first: not the made-up stand-ins
            cls = voicefx.REGISTRY.get(t)
            if cls is not None and cls.downloads(cfg) and net.allowed("voices"):
                cls.prepare(cfg)

        def work():
            try:
                while critters.state(kinds) == critters.LOADING and net.allowed("voices"):
                    time.sleep(TICK_MS / 1000)
                if critters.state(kinds) != critters.READY:
                    raise aipreview.PreviewError(_("its sounds couldn't be downloaded"))
                busy.emit(self._sampled, aipreview.fx_sample(effects), "")
            except aipreview.PreviewError as e:
                busy.emit(self._sampled, None, str(e))
            except Exception as e:  # noqa: BLE001 - the button must come back
                busy.emit(self._sampled, None, errors.plain(e))
        threading.Thread(target=work, name="voice-sample", daemon=True).start()

    def _sample_done(self, data, err: str):
        self._hearing = False
        self.btn_sample.setText(HEAR)
        if data is not None and self.play_sample is not None:
            self.play_sample(data)
        elif err:
            busy.toast(self._parent(), html.escape(
                _("⚠ Couldn't play a sample: {error}", error=err)), "warn")

    def _tile_clicked(self, name: str):
        """A voice card: that voice, on. The one that's on already: the voice changer
        off (a second click undoes the first, no hunting for the switch)."""
        self._end_preview()   # (Edit voice showing another voice: back to the one on)
        if name == self._waiting:   # clicked again while it downloads: don't turn it on
            self.cancel_wait()
            self._refresh()
            return
        if name == CUSTOM:   # Make your own voice: your own mix, on, in Edit voice
            self.begin_make()
            self._refresh()
            self.open_tweak()
            return
        if self.btn_power.isChecked() and name == self._preset:
            self.btn_power.setChecked(False)   # its toggled handler applies it
            return
        self.pick(name)
        self._refresh()   # (a card waiting for its download isn't lit yet)

    def _make_tile(self, name: str, title: str, pic, line_icon: str) -> VoiceTile:
        """A checkable voice card: its picture (ui/kit/visuals/art.py), else a line icon, with the
        name under it."""
        b = VoiceTile(title)
        if self._detailed:
            b.set_detailed(True)
        b.library_card(name != CUSTOM)
        if name != CUSTOM:
            b.sample.connect(lambda: self.hear(name))
            b.tune.connect(lambda: self.bar.tune.emit(name))
        if pic is not None:
            b.setIcon(pic)
            b.setProperty("art", True)
        else:
            icons.set_icon(b, line_icon, "muted", size=TILE_ART, gap=False)   # (follows the theme)
        b.setIconSize(QSize(TILE_ART, TILE_ART))   # a line icon: as tall as a picture
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda __=False, n=name: self._tile_clicked(n))
        if name != CUSTOM:
            b.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            b.customContextMenuRequested.connect(
                lambda pos, n=name, w=b: self._tile_menu(n, w.mapToGlobal(pos)))
        b.star.setChecked(name in self._favs)
        b.star.toggled.connect(lambda on, n=name: self.set_favorite(n, on))
        self.tiles.addButton(b)
        self._tile[name] = b
        return b

    def _fill_saved(self):
        """(Re)make the saved voices' tiles, after "My own mix"."""
        for b in self._saved_tiles:
            self.tiles.removeButton(b)
            self._tile_grid.removeWidget(b)
            self._tile = {n: t for n, t in self._tile.items() if t is not b}
            b.hide()   # until it's gone it would paint over the regrown grid
            b.deleteLater()
        self._saved_tiles = []
        for name in self.store.voices:
            b = self._make_tile(name, name, self.saved_icon(name), "sliders")
            b.set_detail(fx_detail(self.effects_of(name)))
            b.setToolTip(_("Your saved voice “{name}”. Click to turn the voice changer on "
                           "with it; right-click to rename or delete it.", name=name))
            self._saved_tiles.append(b)
        self._place_tiles()
        if getattr(self, "_editor_built", True):
            self.btn_bin.setVisible(bool(self.store.deleted))
        self._refresh()

    def _place_tiles(self):
        """The cards the picked chip shows: All under a heading per group, else one
        group (or your favorites, in the order you starred them) without headings."""
        g, cols = self._tile_grid, self._tile_cols
        names = [n for n in (*voicefx.PRESETS, CUSTOM, *(n for n in self.store.voices
                                                           if n in self._tile))
                 if self.offered(n)]
        for w in (*self._tile.values(), *self._heads.values(), self.random_tile,
                  self.design_tile):
            g.removeWidget(w)
        rows: list[tuple[str, list[str]]]
        if self._group == ALL:
            keys = [MINE, *(k for k, _t, _n in VOICE_GROUPS)]
            rows = [(k, [n for n in names if voice_group(n) == k]) for k in keys]
        elif self._group == FAVS:
            rows = [("", [n for n in self._favs if n in self._tile and self.offered(n)])]
        else:
            rows = [("", [n for n in names if voice_group(n) == self._group])]
        found = self.bar.text()
        if found:
            rows = [(k, [n for n in ns if self.bar.matches(self._tile[n].title, n)])
                    for k, ns in rows]
        shown: set[str] = set()
        self._shown = []
        # (the die needs two voices to pick from: _roll_pool, before they're placed)
        rolls = not found and sum(n != CUSTOM for _h, ns in rows for n in ns) >= 2
        # Describe a voice, with Make your own voice (it makes your own mix too): not
        # offline, it asks a service online
        design = (not found and not net.offline()
                  and any(CUSTOM in ns for _h, ns in rows))
        extras = [w for w, on in ((self.random_tile, rolls), (self.design_tile, design)) if on]
        r = last = last_n = 0
        extra_at = None
        for head, group in rows:
            if not group:
                continue
            if head:
                g.addWidget(self._heads[head], r, 0, 1, cols)
                r += 1
            for i, n in enumerate(group):
                g.addWidget(self._tile[n], r + i // cols, i % cols)
            last, last_n = r, len(group)
            if head == MINE and extras:   # the die stays in Mine's row, wherever it is
                extra_at = (r, last_n)
                last_n += len(extras)
            r += (last_n + cols - 1) // cols
            shown.update(group)
            self._shown += group
        # the die (while there are two voices to pick from) and Describe a voice, right
        # after the last card (Mine's)
        row0, n0 = extra_at or (last, last_n)
        for j, w in enumerate(extras):
            g.addWidget(w, row0 + (n0 + j) // cols, (n0 + j) % cols)
        self.random_tile.setVisible(rolls)
        self.design_tile.setVisible(design)
        for k, lbl in self._heads.items():
            lbl.setVisible(self._group == ALL and any(voice_group(n) == k for n in shown))
        for n, b in self._tile.items():
            b.setVisible(n in shown)
        self.no_favs.setVisible(self._group == FAVS and not shown and not found)
        no_match(self.no_match, found, shown)
        for c in range(MAX_COLS):
            g.setColumnStretch(c, 1 if c < cols else 0)

    def show_detailed(self):
        """Every card the big kind, saying what its voice does (fx_detail)."""
        self._detailed = True
        for b in self._tile.values():
            b.set_detailed(True)
        self._tile_cols = 0   # refit for the new width a voice needs
        self._fit_width(self.width())

    def show_group(self, key: str):
        """Show one chip's voices (ALL, FAVS, MINE or a VOICE_GROUPS key)."""
        self._group = key
        self.bar.set_group(key)
        self._place_tiles()

    def _group_count(self, key: str) -> int:
        """How many voices a group holds (the dropdown's numbers)."""
        names = [n for n in (*voicefx.PRESETS, CUSTOM,
                             *(n for n in self.store.voices if n in self._tile))
                 if self.offered(n)]
        if key == ALL:
            return len(names)
        if key == FAVS:
            return sum(n in self._tile and self.offered(n) for n in self._favs)
        return sum(voice_group(n) == key for n in names)

    @property
    def favorites(self) -> list[str]:
        return list(self._favs)

    def set_favorite(self, name: str, on: bool):
        """Star or unstar a voice: Favorites lists them in the order you starred them."""
        if on == (name in self._favs):
            return
        if on:
            usage.used("voice-favorite")   # the name only (usage.py)
            self._favs.append(name)
            achievements.at_least("favorites", len(self._favs))
        else:
            self._favs.remove(name)
        b = self._tile.get(name)
        if b is not None and b.star.isChecked() != on:
            b.star.setChecked(on)   # (toggled comes back here and finds nothing to do)
        if self._group == FAVS:
            self._place_tiles()
        self._emit()
