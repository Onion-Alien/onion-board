"""Part of the Radio tab (features/radio/radiopanel.py `RadioTab`): the map and the station lists
behind it: building the flat map, the dots and town labels it shows, picking a station on it,
the popular and remembered stations, and what happens when the directory can't be reached."""
from __future__ import annotations

import html
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QWidget

from soundboard.core.reports import usage
from soundboard.i18n import _, ngettext
from soundboard.features.radio import radio, radiodead
from soundboard.features.radio.radio import Station
from soundboard.ui.kit import busy
from soundboard.features.radio.radiolist import MAP_CACHE

if TYPE_CHECKING:
    from typing import Any

    _Base = QWidget
else:
    _Base = object


class RadioMap(_Base):
    if TYPE_CHECKING:   # what RadioTab has that these use
        _flash_until: Any
        _globe_error: Any
        _globe_list: Any
        _globe_shown: Any
        _map_cache: Any
        _outlines_hooked: Any
        _preload_timer: Any
        _query: Any
        _refresh_info: Any
        _reloading: Any
        _results: Any
        _save: Any
        _say: Any
        _search_failed: Any
        _stations: Any
        btn_refresh: Any
        cfg: Any
        dir: Any
        favorites: list[Station]
        flat: Any
        globe_layout: Any
        listctl: Any
        play: Any
        player: Any
        recent: list[Station]

    # ------------------------------------------------------------------ the map
    def _make_flat(self):
        if self.flat is not None:
            return   # start()'s queued call after the map was already made: never two
        from soundboard.features.radio.flatmap import FlatMap
        self.flat = FlatMap()
        self.flat.clicked.connect(self._on_globe_click)
        self.flat.retry.connect(self._reload)
        self.globe_layout.addWidget(self.flat)
        if not self._outlines_hooked:
            self._outlines_hooked = True
            self.dir.outlines_ready.connect(self._on_outlines)
        self.dir.load_outlines()
        if self._globe_error:
            self.flat.show_message(self._globe_error)   # sad Bun on the map says why
            self.listctl._show_list()                   # ... so the list needn't
            self._refresh_info()
        self._push_globe(force=True)
        self._select_on_globe(fly=False)

    def _on_outlines(self, rings: list, labels: list):
        if self.flat is not None:
            self.flat.set_land(rings, labels)

    def _map(self, method: str, *args):
        """Tell the map (once it's made): one of FlatMap's methods."""
        if self.flat is not None:
            getattr(self.flat, method)(*args)

    def _push_globe(self, force: bool = False):
        """Pin the popular stations on the map — only those the filters let through — and
        name the cities and towns they're in."""
        shown = self.listctl._popular_filtered()
        ids = [s.uuid for s in shown]
        if force or ids != self._globe_shown:
            self._globe_shown = ids
            # back to a filter shown before: its towns aren't worked out again
            key = tuple(ids)
            got = self._map_cache.pop(key, None)
            if got is None:
                points = radio.globe_points(shown)
                got = [points, radio.town_labels(points)]
            self._map_cache[key] = got
            while len(self._map_cache) > MAP_CACHE:
                self._map_cache.pop(next(iter(self._map_cache)))
            self._map("set_points", *got[:1], *got[2:])
            self._map("set_towns", got[1])

    def _select_on_globe(self, fly: bool):
        st = self.player.station
        pts = radio.globe_points([st]) if st is not None else []
        self._map("select", pts[0] if pts else None, fly)

    def _on_globe_click(self, uuid: str):
        s = self._stations.get(uuid)
        if s is not None:
            self.play(s)
            self.listctl._highlight(s.uuid)

    # ------------------------------------------------------------------ station lists
    def _remember(self, stations: list[Station]):
        """Fresh directory data wins over what was known, favourites and recents
        included: a station whose stream moved plays again."""
        fresh = {s.uuid: s for s in stations}
        self._stations.update(fresh)
        favs = [fresh.get(f.uuid, f) for f in self.favorites]
        recent = [fresh.get(r.uuid, r) for r in self.recent]
        if favs != self.favorites or recent != self.recent:
            self.favorites, self.recent = favs, recent
            self.cfg.radio["favorites"] = [f.to_saved() for f in favs]
            self.cfg.radio["recent"] = [r.to_saved() for r in recent]
            self._save()

    def _reload(self, *_clicked, direct: bool = False):
        """↻; `direct`: the "without Tor" click after the list didn't answer over Tor."""
        self._globe_error = ""
        self._map("show_message", "")   # the red card goes: Bun tunes in again
        self._map("set_loading", True)
        self._flash_until = 0.0
        self._reloading = True
        busy.set_busy(self.btn_refresh, True)   # back when the list (or an error) is in
        self.dir.load_globe(force=True, direct=direct)
        if self._globe_list:
            self._refresh_info(_("Refreshing the station list…"))
        if not self._globe_list:
            self.listctl._show_list()
            self._refresh_info()

    def _globe_arrived(self, stations: list):
        """New station data from the directory: its map points, town names and dot
        sizes worked out on a thread first (~30 ms of Python, and much longer while
        another thread is busy: on the UI thread it froze the window, and the Radio
        tab's loading circle with it), then taken in (_on_globe_stations)."""
        from soundboard.features.radio.mapparts import plan_points
        self._globe_gen += 1
        gen = self._globe_gen
        alive = radiodead.alive(stations)

        def work():
            points = radio.globe_points(alive)   # (each station's own, kept: made here)
            return [points, radio.town_labels(points), plan_points(points)]

        def take(got):
            if gen == self._globe_gen:   # (not if a newer list came meanwhile)
                self._on_globe_stations(stations, (alive, got))
        self.dir._off_thread(work, take, lambda: take(None))

    def _on_globe_stations(self, stations: list, ready: tuple | None = None):
        """New station data in: the map, the list and the info line. `ready`: (the
        stations not refused, [points, towns, plan] of all of them) from a thread."""
        # the stream decoder's DLLs, loaded on a thread before a station is picked (not
        # at every start-up: +22 MB for someone who never opens the radio). Not while
        # the tab first fills: Windows holds up every DLL load while one loads, and the
        # map's first draw waited out the decoder's, a freeze. A while after the last
        # list (the first few, then all of them).
        self._preload_timer.start()
        self._globe_error = ""
        alive, got = ready if ready is not None else (None, None)
        if alive is None or radiodead.alive(alive) is not alive:   # (refused meanwhile)
            alive, got = radiodead.alive(stations), None
        self._globe_list = alive   # not the ones refused to this listener
        self._map_cache.clear()    # new station data: new points and towns
        if got is not None:   # what the thread worked out is what the map shows
            ids = tuple(s.uuid for s in alive)    # (unless a filter's on)
            if tuple(s.uuid for s in self.listctl._popular_filtered()) == ids:
                self._map_cache[ids] = got
        self._remember(stations)
        self._push_globe(force=True)
        self.listctl._show_list()
        if self._reloading:
            self._reloading = False
            busy.set_busy(self.btn_refresh, False)
            stale = getattr(self.dir, "globe_stale", "")
            if stale:
                self._say(_("Couldn't reach the station directory, showing the saved list."),
                          "warn")
            else:
                self._say(ngettext("Station list updated: {n} station.",
                                   "Station list updated: {n} stations.", len(stations)), "ok")
        else:
            self._refresh_info()

    def _on_refused(self, uuids: list):
        """Stations' servers turned this listener away (radiodead): off the map, the
        Popular list and the search results, which are drawn again."""
        radiodead.mark(uuids)
        usage.used("radio-refused-stations")
        self._globe_list = radiodead.alive(self._globe_list)
        if self._results is not None:
            self._results = radiodead.alive(self._results)
        self._map_cache.clear()
        self._push_globe(force=True)
        self.listctl._show_list()

    def _on_failed(self, kind: str, msg: str):
        if kind == "globe":
            self._preload_timer.start()   # (a saved station may still play)
            self._reloading = False
            busy.set_busy(self.btn_refresh, False)
            # plain words from radio (directory_down / _unreachable / a switch's reason);
            # sad Bun says them on the map, and they stay up (list and info line)
            # until a reload gets through
            self._globe_error = msg or radio.directory_unreachable()
            usage.used("radio-list-down")
            self._map("show_message", self._globe_error)
            self._flash_until = 0.0
            self.listctl._show_list()
            self._refresh_info()
            if msg == radio.directory_silent_over_tor():   # only that click goes direct
                busy.toast(self, html.escape(msg), "error", action=(
                    _("Try this one without Tor"), lambda: self._reload(direct=True)))
        elif self._query:
            self._results, self._search_failed = [], True
            self.listctl._show_list()
            if msg == radio.directory_silent_over_tor():
                busy.toast(self, html.escape(msg), "error", action=(
                    _("Search this without Tor"),
                    lambda q=self._query: self._search_without_tor(q)))
                self._flash_until = 0.0
                self._refresh_info()
                return
            self._say((msg or radio.directory_unreachable()) + " "
                      + _("Press Enter to search again."), "error")

    def _search_without_tor(self, query: str):
        if query != self._query:   # the words changed meanwhile: that's a new search
            return
        self._results, self._search_failed = None, False
        self.listctl._show_list()
        self.dir.search(query, direct=True)
        self._refresh_info(_("Searching…"))
