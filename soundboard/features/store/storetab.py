"""The Store tab: free sounds anyone can add to their board (soundboard.online.services.store),
the best voted first, in categories, and a way to share your own. Sounds the server
brings in from Myinstants are links like any shared one: played and added from that site.
Myinstants, Freesound and SoundBible have lists of their own here too (services.sites).

Nothing goes online until the tab is first opened. Every call runs on a worker thread
and comes back through busy.emit, so a closed tab or window never gets a late answer.

A sound's card is storerow.py, the *Share a sound* window storeshare.py; how the tab fits
its width (storefit.py) and playing from it (storeplay.py) are StoreTab's mixins."""
from __future__ import annotations

import html
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QEvent, QLocale, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QApplication, QComboBox, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMenu, QProgressBar, QPushButton,
                               QScrollArea, QStackedWidget, QStyle, QStyleOptionComboBox,
                               QVBoxLayout, QWidget)

from soundboard.core.community import achievements
from soundboard.core.reports import usage
from soundboard.ui.kit import wheelguard
from soundboard.online.network import net
from soundboard.online.services import sites, store
from soundboard.i18n import _
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons
from soundboard.features.store import storelook
from soundboard.features.store.members import Highlights, Submissions
from soundboard.ui.kit.panels.panel import (CONTROL_H, beta_tag, hint_label, icon_button,
                                     section_label)
from soundboard.ui.kit.controls.cutcombo import CutCombo
from soundboard.ui.kit.layout.steps import finish
from soundboard.features.store.storefit import CARD_GAP, LIST_GAP, StoreFit
from soundboard.features.store.storeplay import StorePlay
from soundboard.features.store.storerow import SoundRow, count_text
from soundboard.features.store.storeshare import ShareDialog, error_text
# (callers import these from here too)
from soundboard.features.store.storefit import CARD_MIN_W, ONE_ROW  # noqa: F401
from soundboard.features.store.storerow import COUNT_W, _blocked, meta_line  # noqa: F401

log = logging.getLogger(__name__)

PREVIEW = "__store_preview"   # the store's "hear it first" voice (headphones only)
SEARCH_WAIT_MS = 400          # typing pauses this long before the store is searched
LINK_TICK_MS = 250            # how often the cards look at what the player is doing
CHIP_W, CHIP_MIN = 44, 28     # a filter chip with only its icon: usual, narrowest
CHIP_GAP = 6                  # between those at their narrowest
QWIDGETSIZE_MAX = 16777215    # (Qt's "no maximum")
SORT_SPARE = 12               # the order box's room past its longest word (fonts differ by PC)
KEEP_S = 300                  # a list (and the categories) shown again this long without asking
# a list's cards are made a few at a time, the window answering between them: 50 at once held
# it for over a second on a slower PC. This many or fewer are quick enough to make at once
CARDS_AT_ONCE = 6
CARDS_SLICE_S = 0.012         # how long one go at making cards runs


@dataclass
class _NewCards:
    """A list on its way into the tab: `made` are its cards so far, hidden and out of the
    grid, so what's on screen stays until all of them are ready."""
    serial: int
    replace: bool
    more: bool
    left: deque
    made: list = field(default_factory=list)
    need: tuple[int, int] = (0, 0)   # (StoreFit._card_need), the widest so far
    began: float = field(default_factory=time.monotonic)


def _country(code: str) -> tuple[str, str]:
    """(its name in its own language, `code`) for a country's two letters."""
    land = QLocale.codeToTerritory(code.upper())
    return (QLocale(QLocale.Language.AnyLanguage, land).nativeTerritoryName()
            or QLocale.territoryToString(land), code)


class _CatCombo(CutCombo):
    """The category dropdown: it asks for at least `hint_w`, so it keeps one width for
    the sounds' categories and the voices' kinds (the search beside it shifted)."""
    hint_w = 0

    def sizeHint(self) -> QSize:
        s = super().sizeHint()
        return QSize(max(s.width(), self.hint_w), s.height())


class StoreTab(StoreFit, StorePlay, QWidget):
    """The Store tab. `add_file(path)` adds a fetched sound to the board; `play(data,
    gain)` plays one to the headphones only (None stops it) and says whether it could;
    `open_privacy()` opens Settings > Privacy & security."""
    clip_ready = Signal(object, str)   # (the window wires every tab's; never sent here)
    active_changed = Signal(bool)
    _featured = Signal(object)
    _listed = Signal(int, object, bool, str)     # worker -> UI: (serial, sounds, more, error)
    _fetched = Signal(object, object, str)       # (row, (what, path), error): "play" / "add"
    _voted = Signal(object, object, str)         # (row, (up, down, mine) or None, error)
    _decoded = Signal(object, object, float, int)   # (row, data, gain, serial)
    _loaded_file = Signal(object, object, float, str, str)   # (sound, data, gain, what, error)
    _cats = Signal(object)                       # [(category, how many)], all; None: failed
    _catalog_got = Signal(object)                # store.Catalog
    _made = False      # every part is in (it can be resized while it's made in pieces)
    _resized = False   # ...and was: fitted to its size once it's made

    def __init__(self, cfg, add_file: Callable[[str], None],
                 play: Callable[[object, float], bool], open_privacy: Callable[[], object],
                 save: Callable[[], None] = lambda: None,
                 link: Callable[[str, str, str], None] = lambda url, name, kind: None,
                 voices=None, link_state: Callable[[str], str] = lambda url: "",
                 play_file: Callable[[object, float, str, str, bool], bool]
                 = lambda data, gain, name, key, now: False, steps: bool = False,
                 overlays=None):
        """With `steps`, only begun: the rest is made a piece at a time by driving
        `build_steps` (kit.steps, a tab's first open)."""
        super().__init__()
        self.cfg = cfg
        self.voices = voices   # ui.storevoices.VoiceHooks: the Voices list (None: Sounds only)
        self.overlays = overlays   # storeoverlays.OverlayHooks: the Overlays list, the same way
        # or "voices" / "overlays": community voices, or overlay layouts, instead of sounds
        self._mode = "sounds"
        self._kind = ""        # the Voices list's kind ("" all)
        self._save = save
        # (url, name, kind): the window's link downloader and player. "now" plays it over
        # a link that's playing, "play" after it, "add"; "pause" (or resume) and "stop"
        self._link = link
        self._link_state = link_state   # a link's state in the player (SoundRow.link_look)
        # (data, gain, name, key, now): an upload's audio to the same player, as a link's
        self._play_file = play_file
        self._add_file = add_file
        self.used = 0   # Play or Add pressed here (its first-visit tour waits on it)
        self._play = play
        self._open_privacy = open_privacy
        self._closed = False
        self._serial = 0          # the newest list asked for (older answers are dropped)
        self._hear_serial = 0
        self._loaded = False
        self._off = False   # showing "The store is off"
        self._offset = 0
        self._pages: dict[tuple, int] = {}   # another site's lists: the page each is on
        self._rows: list[SoundRow] = []
        self._new_cards: _NewCards | None = None   # (_make_cards)
        self._need: tuple[int, int] | None = None   # (_card_needs)
        self._playing: SoundRow | None = None
        self._busy: set[tuple[str, str]] = set()   # (sound id, "play" / "add" / "vote")
        self._listed.connect(self._on_listed)
        self._fetched.connect(self._on_fetched)
        self._voted.connect(self._on_voted)
        self._decoded.connect(self._on_decoded)
        self._loaded_file.connect(self._on_loaded_file)
        self._cats.connect(self._on_cats)
        self._link_tick = QTimer(self, interval=LINK_TICK_MS)   # (while the tab shows)
        self._link_tick.timeout.connect(self._follow_links)
        net.on_change(self._net_changed)   # Settings > Privacy's switch, Offline mode
        self._cat = ""            # the category picked ("" all)
        self._have_cats = False
        # the lists already had, by (mode, order, search, category, kind): (when, items,
        # more), so switching back shows one at once; Refresh asks again
        self._kept: dict[tuple, tuple[float, list, bool]] = {}
        self._kept_cats: tuple[float, object] | None = None
        # every list's first page (store.Catalog): the copy on disk at once, then the
        # store's newest, got as the app starts, so the tab and its categories show at once
        self._catalog: store.Catalog | None = None
        self._catalog_got.connect(self._on_catalog)
        gen = self._build()
        if steps:
            self.build_steps = gen
        else:
            finish(gen)

    def _build(self):
        # the whole tab's width, as the Sounds tab: a wide window gets more cards a row
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)
        # still new: a green Beta tag right after the title
        beta = beta_tag(_("The sound store is new and still changing."))
        # the banner: Bun in his headphones, the title big, what the store is under it
        head = self.banner = storelook.StoreBanner()
        hv = QVBoxLayout(head)
        hv.setContentsMargins(14, 12, 14, 14)
        hv.setSpacing(10)
        top = self._top_row = QHBoxLayout()
        top.setSpacing(8)
        self.bun = storelook.make_bun(72)
        top.addWidget(self.bun, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addSpacing(4)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addStretch(1)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.title = QLabel(_("Community"))
        self.title.setObjectName("storetitle")
        # the kit's display size (a whole page's title); a style sheet, as the theme's
        # QLabel font would win over setFont
        self.title.setStyleSheet("font-size: 17pt; font-weight: 800; background: transparent;")
        title_row.addWidget(self.title)
        title_row.addWidget(beta, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        words.addLayout(title_row)
        # (one line for every list: the same words as the tab's tooltip)
        self.tagline = hint_label(_("Sounds and voices players share, voted on by everyone: "
                                    "add them to your board or share your own"))
        words.addWidget(self.tagline)
        words.addStretch(1)
        top.addLayout(words, 1)
        self.history = QPushButton(_("My submissions"))
        self.history.setMinimumWidth(40)
        self.history.setToolTip(self.history.text())
        self.history.setAccessibleName(self.history.text())
        icons.set_icon(self.history, "history")
        # (only for Sounds, its room kept: the tagline never rewraps on the switch)
        keep = self.history.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.history.setSizePolicy(keep)
        self.history.clicked.connect(self._show_history)
        top.addWidget(self.history)
        hv.addLayout(top)
        yield
        # a wide tab: My submissions and Share by the title, then Sounds, Voices or Overlays, the
        # search and Refresh, then every filter on one row. A narrow one puts Share and
        # the category in the toolbar, on two rows, so the card fits the smallest window
        # (wider, a narrow window became the mini player)
        self.mode_btns: dict[str, QPushButton] = {}
        self.modes_box = QWidget()
        modes = QHBoxLayout(self.modes_box)
        modes.setContentsMargins(0, 0, 0, 0)
        modes.setSpacing(4)
        lists = [("sounds", _("Sounds"), "sounds")]
        if self.voices is not None:
            lists.append(("voices", _("Voices"), "voice"))
        if self.overlays is not None:
            lists.append(("overlays", _("Overlays"), "layers"))
        if len(lists) > 1:
            for key, text, icon in lists:
                b = QPushButton(text)
                b.setAccessibleName(text)
                b.setCheckable(True)
                b.setAutoExclusive(True)
                b.setChecked(key == "sounds")
                icons.set_icon(b, icon, "text", "on_accent")
                b.clicked.connect(lambda _c=False, k=key: self._mode_clicked(k))
                modes.addWidget(b)
                self.mode_btns[key] = b
        else:
            self.modes_box.hide()
        self.search = QLineEdit()
        self.search.setPlaceholderText(_("Search sounds"))
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName(_("Search sounds"))
        self.search.setMinimumWidth(120)
        self._search_wait = QTimer(self, singleShot=True, interval=SEARCH_WAIT_MS)
        self._search_wait.timeout.connect(self.reload)
        self.search.textChanged.connect(self._typed)
        self.search.returnPressed.connect(self._search_now)
        yield
        # the sounds' categories (or the voices' kinds), each with how many
        self.cat_pick = _CatCombo()
        self.cat_pick.setAccessibleName(_("Category"))
        self.cat_pick.setToolTip(_("Category"))
        self.cat_pick.setPlaceholderText(_("All categories"))   # every sound, by Added
        self.cat_pick.activated.connect(self._cat_picked)
        self.btn_share = QPushButton(_("Share a sound"))
        self.btn_share.setObjectName("primary")
        self._share_words = True   # (a narrow tab: its icon only, the words its tooltip)
        icons.set_icon(self.btn_share, "upload", "on_accent", "on_accent")
        self.btn_share.clicked.connect(lambda: {
            "voices": self.share_voice, "overlays": self.share_overlay}.get(
                self._mode, self.share)())
        self.btn_reload = icon_button("reload", _("Refresh"), quiet=False)
        self.btn_reload.clicked.connect(lambda: self.reload(fresh=True))
        # (in a box that only asks for the two rows' width: asking for one row's, a
        # narrow tab could never get narrow enough to switch to two)
        self.toolbar = QWidget()
        self.toolbar.setObjectName("storebar")   # (theme.py: Share greyed out while down)
        tv = QVBoxLayout(self.toolbar)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(10)
        self._bars = (QHBoxLayout(), QHBoxLayout())
        for bar in self._bars:
            bar.setSpacing(8)
            tv.addLayout(bar)
        hv.addWidget(self.toolbar)
        self._one_row: bool | None = None
        self._cat_short: list[str] = []   # the dropdown's names it always has room for
        self._source = ""
        yield
        self.filters = QWidget()
        self.filters.setMinimumWidth(1)
        # (one row at every width: with the order under the chips, Voices and the other
        # sites hid one of the two and its room stayed as an empty band)
        filters = self._filter_row = QHBoxLayout(self.filters)
        filters.setContentsMargins(0, 0, 0, 0)
        filters.setSpacing(8)
        self.sources: dict[str, QPushButton] = {}
        for key, label, icon in (("", _("All sounds"), storelook.ALL_ICON),
                                 ("members", _("Community uploads"), "upload"),
                                 ("links", _("Links"), "link"),
                                 *((k, sites.NAMES[k], sites.ICONS[k]) for k in sites.NAMES)):
            btn = QPushButton(label)
            # (small round chips, so this row never reads as a second Sounds / Voices)
            btn.setObjectName("filterchip")
            btn.setToolTip(label)
            btn.setAccessibleName(label)
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.setChecked(not key)
            icons.set_icon(btn, icon, "text", "on_accent")
            btn.clicked.connect(lambda checked=False, k=key: self._source_clicked(k))
            keep = btn.sizePolicy()   # (hidden for Voices, its room kept: the order stays)
            keep.setRetainSizeWhenHidden(True)
            btn.setSizePolicy(keep)
            filters.addWidget(btn)
            self.sources[key] = btn
        filters.addStretch()
        self.sort_pick = CutCombo()
        self.sort_pick.setAccessibleName(_("Sort by"))
        self.sort_pick.setToolTip(_("Sort by"))
        self.sort_pick.addItem(_("Trending"), "trending")
        self.sort_pick.addItem(_("Most liked"), "top")
        self.sort_pick.addItem(_("Newest"), "new")
        icons.set_item_icons(self.sort_pick, ["flame", "like", "history"])
        wheelguard.snug_combo(self.sort_pick)
        self.sort_pick.activated.connect(self._sort_picked)
        keep = self.sort_pick.sizePolicy()   # (no order on another site: its room kept)
        keep.setRetainSizeWhenHidden(True)
        self.sort_pick.setSizePolicy(keep)
        filters.addWidget(self.sort_pick)
        # Myinstants' charts, in the order's place
        self.country_pick = CutCombo(whole_names=True)
        self.country_pick.setAccessibleName(_("Country"))
        for code in sites.REGIONS:
            self.country_pick.addItem(*_country(code))
        here = QLocale.system().name()[-2:].lower()
        self.country_pick.setCurrentIndex(max(0, self.country_pick.findData(here)))
        wheelguard.snug_combo(self.country_pick)
        self.country_pick.activated.connect(lambda _i: self.reload())
        self.country_pick.hide()
        filters.addWidget(self.country_pick)
        hv.addWidget(self.filters)
        yield
        # one height for every control, so the rows and their ends line up
        for w in (self.history, self.btn_share, *self.mode_btns.values(), self.search,
                  self.cat_pick, self.sort_pick, self.country_pick):
            w.setFixedHeight(CONTROL_H)
        self.btn_reload.setFixedSize(CONTROL_H, CONTROL_H)
        self._lay_toolbar(False)
        self._fit_sources()
        col.addWidget(head)
        self._sort = "trending"   # the default (the dropdown picks Most liked)

        yield
        # the list, or a message in its place (loading, nothing found, off, failed)
        self.stack = QStackedWidget()
        scroll = self.list_area = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # Tab goes straight to the cards' buttons
        scroll.viewport().installEventFilter(self)   # resized: the columns line up again
        # (shown or hidden: its room is kept, so the cards never change width, _bar_room)
        scroll.verticalScrollBar().installEventFilter(self)
        body = QWidget()
        self._list = QVBoxLayout(body)
        self._list.setContentsMargins(0, 0, LIST_GAP, 0)   # cards end before the scroll bar
        self._list.setSpacing(CARD_GAP)
        self._grid = QGridLayout()   # the cards: as many a row as fit (_fit_columns)
        self._grid.setSpacing(CARD_GAP)
        self._cols = 0
        self.highlights = Highlights(self)
        self._highlights_until = 0.0
        self._strip_on = True   # (off over the voices: _strip_for_list)
        self._fetching_highlights = False
        self._featured.connect(self._on_featured)
        self._list.addWidget(self.highlights)
        self._list.addLayout(self._grid)
        self._fill_cats([])
        self.btn_more = QPushButton(_("Show more"))
        self.btn_more.clicked.connect(self.more)
        self.btn_more.hide()
        self._list.addWidget(self.btn_more, 0, Qt.AlignmentFlag.AlignHCenter)
        self._list.addStretch(1)
        scroll.setWidget(body)
        self.stack.addWidget(scroll)
        self.message = QWidget()
        mv = QVBoxLayout(self.message)
        mv.setContentsMargins(12, 8, 12, 8)
        mv.setSpacing(6)
        mv.addStretch(1)
        self.msg_icon = QLabel()
        self.msg_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mv.addWidget(self.msg_icon)
        self.msg_title = section_label("")
        self.msg_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mv.addWidget(self.msg_title)
        self.msg_text = hint_label("")
        self.msg_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mv.addWidget(self.msg_text)
        br = QHBoxLayout()
        br.addStretch(1)
        self.msg_bar = QProgressBar()   # (only while the store loads)
        self.msg_bar.setObjectName("downloadprogress")
        self.msg_bar.setTextVisible(False)
        self.msg_bar.setFixedSize(220, 4)
        self.msg_bar.setAccessibleName(_("Loading the store…"))
        self.msg_bar.hide()
        mv.addSpacing(6)
        mv.addWidget(self.msg_bar, 0, Qt.AlignmentFlag.AlignHCenter)
        self.msg_btn = QPushButton()
        self.msg_btn.clicked.connect(self._message_action)
        br.addWidget(self.msg_btn)
        br.addStretch(1)
        mv.addLayout(br)
        mv.addStretch(2)
        self._msg_do: Callable[[], object] | None = None
        # in the list, under the members' strip, in the cards' place: loading, nothing
        # found or switched off, the strip and the list's top stay where they are
        self.message.hide()
        self._list.insertWidget(1, self.message)
        yield
        # the list couldn't be had (the store's down, no connection): sad Bun says so
        from soundboard.ui.kit.dialogs import oops
        self.oops = oops.OopsPanel()
        self.oops_page = oops.centred(self.oops)
        self.stack.addWidget(self.oops_page)
        self.failed = False   # the list couldn't be had (the tab's tour asks, tabtours.py)
        col.addWidget(self.stack, 1)
        self.note = QLabel()   # the last action's result, for screen readers and tests
        self.note.hide()
        self._made = True
        if self._resized:
            self._fit_size()
        # last: its answer fills the categories and the list made above
        QTimer.singleShot(0, self, self._get_catalog)

    def install(self) -> str:
        """This install's store id (made, and saved, the first time)."""
        new = not getattr(self.cfg, "store_id", "")
        sid = store.install_id(self.cfg)
        if new:
            self._save()
        return sid

    # ------------------------------------------------------------------ the main window
    def start(self):
        pass

    def stop(self):
        self._stop_preview()

    def stop_all(self):
        self._stop_preview()

    def is_active(self) -> bool:
        return False

    def retheme(self):
        self._need = None   # (another style's padding: the cards measured again)
        QTimer.singleShot(0, self, lambda: self._fit_columns(force=True))

    def shutdown(self):
        self._closed = True
        self._search_wait.stop()
        self._link_tick.stop()
        self._stop_preview()
        self._drop_new_cards()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._made:
            self._fit_size()
        else:   # (the window's edge dragged, its page pictured: livesize.LiveResize)
            self._resized = True

    def _fit_size(self):
        self._fit_buns()
        self._fit_toolbar()

    def _fit_buns(self):
        """The banner's Bun when there's room (`fits`), never while the red card's sad
        Bun is out (one Bun at a time)."""
        self.bun.setVisible(storelook.fits(self.width(), self.height())
                            and not getattr(self, "failed", False))

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Type.Resize and obj is self.list_area.viewport():
            self._keep_bar_room()
            self._fit_columns()
            self._fit_message()
            self._hold_rows()
        elif (e.type() in (QEvent.Type.Show, QEvent.Type.Hide)
              and obj is self.list_area.verticalScrollBar()):
            self._keep_bar_room()
            self._fit_columns()
        return super().eventFilter(obj, e)

    def showEvent(self, e):
        super().showEvent(e)
        # nothing goes online until the tab is first opened; switched back on in
        # Settings meanwhile, the list comes when it's shown again
        if not self._loaded or (self._off and net.allowed(self._feature())):
            self._loaded = True
            QTimer.singleShot(0, self, self.reload)
        elif self._loaded:
            self._update_highlights()
        self._link_tick.start()

    def _net_changed(self):
        QTimer.singleShot(0, self, self._follow_switch)   # (any thread)

    def _follow_switch(self):
        """Switched off while a list loads, its cut connection's late failure said
        "Couldn't open the store": say it's off at once (and drop that answer). Back
        on, the list comes again if the tab is showing."""
        if self._closed or not self._loaded:
            return
        on = net.allowed(self._feature())
        if not on and not self._off or on and self._off and self.isVisible():
            back = on and self._off
            self.reload()
            if back:   # (the list just went to "Loading": say why it came back)
                busy.toast(self, _("✓ The store is on again: loading it."), "ok",
                           key="store-switch")

    def hideEvent(self, e):
        self._stop_preview()   # another tab: the sample stops (a link plays on)
        self._link_tick.stop()
        super().hideEvent(e)

    # ------------------------------------------------------------------ the list
    def _sort_key(self) -> str:
        return self._sort

    def _get_catalog(self):
        def run():
            saved = store.saved_catalog()
            if saved is not None:
                busy.emit(self._catalog_got, saved)
            if self._closed or not net.allowed(store.FEATURE):
                return
            try:
                busy.emit(self._catalog_got, store.fetch_catalog())
            except Exception as e:  # noqa: BLE001 - the lists are asked for one by one then
                log.info("couldn't read the store's catalog: %s", e)
        threading.Thread(target=run, daemon=True, name="store-catalog").start()

    def _on_catalog(self, got: store.Catalog):
        if self._closed or (self._catalog is not None and got.built < self._catalog.built):
            return
        self._catalog = got
        if not self._have_cats and self._mode == "sounds":
            self._on_cats((got.cats, got.total))
        # opened before it came, the list still loading or couldn't be had: it's here now
        if (self._loaded and not self._rows
                and self._new_cards is None and self._from_catalog() is not None):
            self.reload()

    def _from_catalog(self) -> tuple[list, bool] | None:
        """The list asked for, from the catalog: the first page of an order, of the
        store's own or of a category (not a search, nor the voices)."""
        if (self._catalog is None or self._mode != "sounds" or self._source
                or self.search.text().strip()):
            return None
        return self._catalog.get(self._sort_key(), self._cat)

    def set_sort(self, key: str):
        """Trending (popular right now, the default), Votes (the best voted first, "top")
        or Added (the newest first, "new")."""
        self._sort = key if key in ("top", "new") else "trending"
        self.sort_pick.setCurrentIndex(self.sort_pick.findData(self._sort))
        self.reload()

    def set_source(self, key: str):
        self._source = key
        self.sources[key].setChecked(True)
        self.reload()

    def _source_clicked(self, key: str):
        """A chip clicked: the one already shown does nothing (it reloaded the list,
        fading the cards for nothing)."""
        if key == self._source:
            self.sources[key].setChecked(True)
            return
        if key in sites.NAMES:
            usage.used(f"store-site-{key}")   # never what was searched there
        self.set_source(key)

    def _mode_clicked(self, mode: str):
        if mode == self._mode:
            self.mode_btns[mode].setChecked(True)
            return
        self.set_mode(mode)

    def _sort_picked(self, i: int):
        key = self.sort_pick.itemData(i)
        if key == self._sort:   # (the order already shown: nothing to load)
            return
        if key != "trending":
            usage.used(f"store-sort-{key}")
        self.set_sort(key)

    def _fit_sort(self):
        """The order box and its open list wide enough for the longest order whole, with
        room to spare: sized to the measured words alone, "Most liked" lost its end on
        PCs whose fonts draw a pixel or two wider."""
        cb = self.sort_pick
        opt = QStyleOptionComboBox()
        cb.initStyleOption(opt)
        room = cb.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt,
                                         QStyle.SubControl.SC_ComboBoxEditField, cb).width()
        frame = max(0, cb.width() - room)
        words = max((cb.fontMetrics().horizontalAdvance(cb.itemText(i))
                     for i in range(cb.count())), default=0)
        cb.setMinimumWidth(words + cb.iconSize().width() + 4 + frame + SORT_SPARE)
        # (the countries in the same room: the chips stay put on Myinstants)
        self.country_pick.setFixedWidth(max(cb.minimumWidth(), cb.sizeHint().width()))
        view = cb.view()
        view.setMinimumWidth(view.sizeHintForColumn(0) + 40 + SORT_SPARE)

    def _fit_sources(self):
        """The chips and the order on one row: the names go one by one as the tab gets
        narrower (their tooltips say them), then the chips left with only an icon shrink."""
        self._fit_sort()
        room = self.width() - 30   # (the banner's side margins and border)
        order = max(self.sort_pick.minimumWidth(), self.sort_pick.sizeHint().width())
        chips = self.sources
        rest = order
        if self._one_row:   # (the category is on this row too)
            rest += self.cat_pick.sizeHint().width() + 8
        for button in chips.values():
            button.setText(button.toolTip())
        # another site has no categories: the box goes, but beside the search it's only
        # greyed out (the search would grow and shrink on every click)
        self.cat_pick.setVisible(not self._one_row or self._has_cats())
        wide = {key: button.sizeHint().width() for key, button in chips.items()}
        bare: list[str] = []   # the chips with only their icon
        for key in ("links", "members", "", *sites.NAMES):
            if sum(wide.values()) + 8 * len(chips) + rest <= room:
                break
            chips[key].setText("")
            wide[key] = CHIP_W
            bare.append(key)
        gap = 8
        if sum(wide.values()) + 8 * len(chips) + rest > room:   # (every name is off)
            gap = CHIP_GAP
            each = (room - rest) // len(chips) - gap
            wide = dict.fromkeys(chips, max(CHIP_MIN, min(CHIP_W, each)))
        self._filter_row.setSpacing(gap)
        for key, button in chips.items():
            button.setMinimumWidth(wide[key] if key in bare else 0)
            button.setMaximumWidth(wide[key] if key in bare else QWIDGETSIZE_MAX)
        # a language with a long order in the smallest window: it ends in "…"
        left = max(0, room - sum(wide.values()) - gap * len(chips) - (rest - order))
        if left < order:
            self.sort_pick.setMinimumWidth(left)
            self.country_pick.setFixedWidth(left)
        self.history.setText(self.history.toolTip() if self.width() >= 720 else "")

    def _show_history(self):
        if not net.allowed(store.FEATURE):
            busy.toast(self.window(), html.escape(net.off_message(store.FEATURE)), "error")
            return
        Submissions(self.install(), self).show()

    def show_members(self):
        """The strip's All: every member upload (from Voices too)."""
        if self._mode != "sounds":
            self.set_mode("sounds")
        self._source_clicked("members")

    def _update_highlights(self, fresh: bool = False):
        """The members' strip, the same over every list of sounds (each source, order,
        category, search): hidden there, the cards below jumped up and back on every
        click. Its room is kept until the store says what's new; it goes only when
        there's nothing, over the voices, or when the store is off."""
        visible = net.allowed(store.FEATURE)
        h = self.highlights
        h.setVisible(visible and self._strip_on and (bool(h.rows) or not h.answered))
        self._fit_message()
        if not visible or self._mode != "sounds" or self._fetching_highlights:
            return
        if not fresh and time.monotonic() < self._highlights_until:
            return
        self._fetching_highlights = True

        def run():
            try:
                sounds = store.featured()
            except Exception as e:  # noqa: BLE001
                log.info("couldn't read member uploads: %s", e)
                sounds = []
            busy.emit(self._featured, sounds)

        threading.Thread(target=run, daemon=True, name="store-featured").start()

    def _strip_for_list(self):
        """The members' strip holds sounds, so it isn't over the voices. It comes and goes
        with the list's own cards: at the click, the old ones would jump first."""
        on = self._mode == "sounds"
        if on != self._strip_on:
            self._strip_on = on
            self._update_highlights()

    def _on_featured(self, sounds):
        self._fetching_highlights = False
        if not self._closed:
            self._highlights_until = time.monotonic() + KEEP_S
            self.highlights.fill(sounds)
            self._update_highlights()

    def set_cat(self, key: str):
        """Only one category's sounds ("" all of them)."""
        self._cat = key if key in store.CATS else ""
        self._show_picked(self._cat)
        self.reload()

    def _show_picked(self, key: str):
        i = self.cat_pick.findData(key)
        if i >= 0 or not key:
            self.cat_pick.setCurrentIndex(i)

    def _cat_picked(self, i: int):
        key = self.cat_pick.itemData(i) or ""
        if key == (self._kind if self._mode == "voices" else self._cat):
            return   # (the one already shown: nothing to load)
        if self._mode == "voices":
            self.set_kind(key)
        else:
            if key:
                usage.used("store-category")
            self.set_cat(key)

    def set_mode(self, mode: str):
        """Sounds, Voices or Overlays: the list, its chips and the Share button change with
        it."""
        there = {"voices": self.voices, "overlays": self.overlays}.get(mode)
        self._mode = mode if there is not None else "sounds"
        if self._mode in self.mode_btns:
            self.mode_btns[self._mode].setChecked(True)
        sounds = self._mode == "sounds"
        self._share_look()
        # (the row stays, with its order: only the sounds' own chips go, so the list
        # never jumps up or down on the switch)
        for chip in self.sources.values():
            chip.setVisible(sounds)
        self.history.setVisible(sounds)
        self._show_cats()
        self.reload()

    def set_kind(self, kind: str):
        """Only one kind of voice ("" all of them)."""
        self._kind = kind if kind in ("fx", "ai", "setup") else ""
        self._show_picked(self._kind)
        self.reload()

    def _show_cats(self):
        """The dropdown's choices: the sounds' categories, or the voices' kinds."""
        if self._mode == "sounds":
            self._fill_cats([])
            self._fetch_cats()
            return
        if self._mode == "overlays":   # (none: the box goes, or is greyed out)
            self._fill_cats([])
            return
        from soundboard.features.store.storevoices import kind_chips
        self._fill_cats([(key, text, storelook.KIND_ICON.get(key, storelook.ALL_ICON))
                         for key, text in kind_chips() if key])
        self._show_picked(self._kind)

    def _fill_cats(self, items: list[tuple[str, str, str]]):
        self.cat_pick.clear()
        items = [("", _("All categories"), storelook.ALL_ICON), *items]
        self._cat_short = [items[0][1]]
        for key, text, _icon in items:
            self.cat_pick.addItem(text, key)
        names = [i for _k, _t, i in items]
        icons.set_item_icons(self.cat_pick, names)
        self._show_picked(self._kind if self._mode == "voices" else self._cat)
        self._hold_cat_width(texts=[t for _k, t, _i in items])
        wheelguard.snug_combo(self.cat_pick)
        # the list as wide as its longest name (+ padding and scroll bar), never cut off
        view = self.cat_pick.view()
        view.setMinimumWidth(view.sizeHintForColumn(0) + 40)
        if self._one_row is not None:   # (its width changed: still room for one row?)
            self._fit_toolbar()

    def _hold_cat_width(self, texts: list[str]):
        """The dropdown never narrower than it has been, nor than the voices' kinds
        need: switching Sounds / Voices or a category, the toolbar stays put."""
        cb = self.cat_pick
        assert isinstance(cb, _CatCombo)
        fm = cb.fontMetrics()
        mine = max(fm.horizontalAdvance(t) for t in texts)
        more = 0
        if self.voices is not None:
            from soundboard.features.store.storevoices import kind_chips
            more = max(fm.horizontalAdvance(t) for _k, t in kind_chips()) - mine
        cb.hint_w = max(cb.hint_w, QComboBox.sizeHint(cb).width() + max(0, more))
        cb.updateGeometry()

    def _fetch_cats(self, fresh: bool = False):
        kept = self._kept_cats
        if kept is not None and time.monotonic() - kept[0] < KEEP_S:
            self._on_cats(kept[1])
            return
        if self._catalog is not None and not fresh:
            self._on_cats((self._catalog.cats, self._catalog.total))
            return
        install = self.install()

        def run():
            try:
                got = store.categories(install)
                self._kept_cats = (time.monotonic(), got)
                busy.emit(self._cats, got)
            except Exception as e:  # noqa: BLE001 - the list says why; the chips just wait
                log.info("couldn't read the store's categories: %s", e)
                busy.emit(self._cats, None)
        threading.Thread(target=run, daemon=True, name="store-cats").start()

    def _on_cats(self, got):
        if self._closed:
            return
        self._share_look()
        if got is None or self._mode != "sounds":
            return
        cats, _total = got
        self._have_cats = True
        # the biggest first; the name, then how many in brackets (a bare number after
        # the name read as part of it: "Memes 7")
        self._fill_cats([(key, f"{store.cat_name(key)} ({count_text(n)})",
                          storelook.CAT_ICON.get(key, storelook.ALL_ICON))
                         for key, n in sorted(cats, key=lambda c: -c[1])
                         if key != store.OURS])
        self._show_picked(self._cat)

    def _say(self, icon: str, title: str, text: str, button: str = "",
             do: Callable[[], object] | None = None):
        """The page in place of the list: `icon` over a title, a line and a button
        (a list that couldn't be had: `_problem`)."""
        self.failed = False
        self.msg_icon.setPixmap(icons.pixmap(icon, 44, icons.resolve("muted")))
        self._fit_buns()
        # Bun's down when the store can't show anything, fine while it loads
        self.bun.sad = 0.0 if icon == "store" and not button else 0.7
        self.msg_title.setText(title)
        self.msg_text.setText(text)
        self.msg_text.setVisible(bool(text))
        self.msg_btn.setText(button)
        self.msg_btn.setVisible(bool(button))
        self.msg_bar.hide()
        self._msg_do = do
        self.btn_more.hide()
        self.message.show()
        self._fit_message()
        self.stack.setCurrentWidget(self.list_area)
        self.list_area.verticalScrollBar().setValue(0)

    def _fit_message(self):
        """The message as tall as the list's room under the strip: in its middle."""
        if self.message.isHidden():
            return
        h = self.list_area.viewport().height()
        if not self.highlights.isHidden():
            h -= self.highlights.sizeHint().height() + CARD_GAP
        self.message.setMinimumHeight(max(self.message.sizeHint().height(), h - 2))

    def _say_loading(self):
        """The page while the store loads: the bar runs until it's known how much is left
        (`_make_cards` then fills it)."""
        self._say("store", _("Loading the store…"), "")
        self.msg_bar.setRange(0, 0)
        self.msg_bar.show()

    def _problem(self, title: str, line: str, fixable: bool = True):
        """The list couldn't be had (the store's down, no connection): the red card in
        its place, Try again reloads. `fixable=False`: the server's down, nothing for
        the user to do but wait."""
        self.failed = True
        self._fit_buns()
        self.oops.show_problem(title, html.escape(line, quote=False),
                               lambda: self.reload(fresh=True),
                               fixable=fixable)
        self.stack.setCurrentWidget(self.oops_page)

    def _message_action(self):
        if self._msg_do is not None:
            self._msg_do()

    def reload(self, fresh: bool = False):
        """The list again from the top (the search, the order or the category changed,
        Refresh). One had in the last few minutes is shown again as it was; `fresh`
        (Refresh, Try again) asks the store for everything again."""
        self._search_wait.stop()
        self._offset = 0
        if fresh:
            self._pages.clear()
            self._kept.clear()
            self._kept_cats = None
            # (their counts too; failed, they'd come from the catalog kept on disk and
            # the store never asked again, so Share stayed off once it was back)
            if self._mode == "sounds" and (self._have_cats or store.failing("/v1/categories")):
                self._fetch_cats(fresh=True)
            if store.failing("/v1/catalog"):   # (only asked for at start otherwise)
                self._get_catalog()
        self._update_highlights(fresh)
        self._fetch_list(replace=True, fresh=fresh)

    def _site(self) -> str:
        """The other site listed (sites.NAMES), or "" for the store's own lists."""
        return self._source if self._mode == "sounds" and self._source in sites.NAMES else ""

    def _has_cats(self) -> bool:
        """Can what's listed be narrowed down to a category (or a kind of voice)?"""
        return self._mode != "overlays" and not self._site()

    def _feature(self) -> str:
        """The Privacy switch what's listed is under."""
        site = self._site()
        return sites.feature(site) if site else store.FEATURE

    def _typed(self, text: str):
        """The store is searched as you type. Another site waits for Enter: it's never sent
        half a word, and Freesound only takes a few searches a day."""
        if not self._site() or not text.strip():
            self._search_wait.start()

    def _search_now(self):
        if self._search_wait.isActive() or self._site():
            self.reload()

    def _show_filters(self):
        """The search's hint, and the filters what's listed has: Myinstants a country
        instead of an order, and no other site has the store's categories."""
        site = self._site()
        self.search.setPlaceholderText(
            _("Search the voices") if self._mode == "voices"
            else _("Search the layouts") if self._mode == "overlays"
            else _("Search {site}, then press Enter", site=sites.NAMES[site]) if site
            else _("Search sounds"))
        instants = site == "myinstants"
        keep = self.sort_pick.sizePolicy()
        keep.setRetainSizeWhenHidden(not instants)
        self.sort_pick.setSizePolicy(keep)
        self.sort_pick.setVisible(not site)
        self.country_pick.setVisible(instants)
        self.country_pick.setEnabled(not self.search.text().strip())   # (a search is worldwide)
        self.cat_pick.setEnabled(self._has_cats())   # (or gone: _fit_sources)
        self._fit_sources()

    def _list_key(self) -> tuple:
        return (self._mode, self._sort_key(), self.search.text().strip(),
                self._cat, self._kind, self._source, self.country_pick.currentData())

    def more(self):
        self._fetch_list(replace=False)

    def _fetch_list(self, replace: bool, fresh: bool = False):
        if self._closed:
            return
        self._show_filters()
        site, feature = self._site(), self._feature()
        self._off = not net.allowed(feature)
        if self._off:
            self._serial += 1   # a list still on its way would say "Couldn't open" over this
            busy.set_busy(self.btn_more, False)
            self._clear()
            self._say("offline", _("{site} is off", site=sites.NAMES[site]) if site
                      else _("The store is off"), net.off_message(feature),
                      _("Privacy && security settings"), self._open_privacy)
            return
        key = self._list_key()
        kept = self._kept.get(key) if replace else None
        if kept is not None and time.monotonic() - kept[0] < KEEP_S:
            self._serial += 1
            busy.set_busy(self.btn_more, False)
            self._on_listed(self._serial, (True, list(kept[1]), False, None), kept[2], "")
            return
        listed = self._from_catalog() if replace and not fresh else None
        if listed is not None:
            self._serial += 1
            busy.set_busy(self.btn_more, False)
            self._on_listed(self._serial, (True, listed[0], False, None), listed[1], "")
            return
        self._serial += 1
        serial, sort, query, offset, cat = (self._serial, self._sort_key(), self.search.text(),
                                            0 if replace else self._offset, self._cat)
        source, country = self._source, self.country_pick.currentData()
        page = 0 if replace else self._pages.get(key, 0) + 1
        install, mode, kind = self.install(), self._mode, self._kind
        if replace:
            # the cards shown stay as they are until the new ones take their place: the
            # whole list going to "Loading" and back flashed on every category picked,
            # and greying them out flashed on every filter clicked
            if not (self._rows and self.stack.currentWidget() is self.list_area):
                self._strip_for_list()
                self._say_loading()
            if not self._have_cats and mode == "sounds":
                self._fetch_cats()
        else:
            busy.set_busy(self.btn_more, True)

        def run():
            try:
                if mode == "voices":
                    from soundboard.online.services import storevoices
                    found, more = storevoices.browse(install, kind, sort, query, offset)
                elif mode == "overlays":
                    from soundboard.features.sounds.overlays import overlayshare
                    found, more = overlayshare.browse(install, sort, query, offset)
                elif site:
                    found, more = sites.browse(site, query, page, country)
                else:
                    found, more = store.browse(install, sort, query, offset, cat, source)
                busy.emit(self._listed, serial, (replace, found, False, key), more, "")
            except Exception as e:  # noqa: BLE001 - offline, switched off, the server…
                log.info("couldn't read the store: %s", e)
                busy.emit(self._listed, serial,
                          (replace, None, e if isinstance(e, (store.StoreDown, sites.Limit))
                           else None, None),
                          False,
                          error_text(e))
        threading.Thread(target=run, daemon=True, name="store-list").start()

    def _on_listed(self, serial: int, got, more: bool, err: str):
        if self._closed or serial != self._serial:
            return
        replace, found, down, key = got
        self._drop_new_cards()
        self._share_look()
        if found is None:
            busy.set_busy(self.btn_more, False)
            if replace and isinstance(down, sites.Limit):   # (nothing's broken: no red card)
                self._clear()
                self._say("clock", sites.NAMES["freesound"], str(down))
            elif replace and down:
                usage.used("store-maintenance" if down.back else "store-down")
                self._clear()
                self._problem(*store.down_words(down.back), fixable=False)
            elif replace:
                self._clear()
                site = self._site()
                usage.used(f"store-site-failed-{site}" if site else "store-list-failed")
                self._problem(_("Couldn't open {site}", site=sites.NAMES[site]) if site
                              else _("Couldn't open the store"), err)
            else:
                busy.toast(self.window(), html.escape(err), "error")
            return
        if key is not None:   # (None: shown from _kept)
            self._pages[key] = 0 if replace else self._pages.get(key, 0) + 1
            now = time.monotonic()
            self._kept = {k: v for k, v in self._kept.items() if now - v[0] < KEEP_S}
            had = None if replace else self._kept.get(key)
            self._kept[key] = ((had[0], had[1] + list(found), more) if had
                               else (now, list(found), more))
        new = self._new_cards = _NewCards(serial, replace, more, deque(found))
        if len(found) > CARDS_AT_ONCE and replace and not self._rows:
            self._say_loading()
            self.msg_bar.setRange(0, len(found))
            self.msg_bar.setValue(0)
        self._make_cards(new)

    def _make_cards(self, new: _NewCards):
        """Some of a list's cards, then back to the window until the next go. Its cards go
        in together when the last one is made (`_cards_made`)."""
        if self._new_cards is not new:
            return
        if new.serial != self._serial or self._closed:   # (another list was asked for)
            self._drop_new_cards()
            return
        from soundboard.online.services.storevoices import Voice
        from soundboard.features.store.storevoices import VoiceRow
        # made inside the list: joining it from outside (addWidget) styled each card twice,
        # half the cost of a page and a 5 s+ stall on a slower PC
        body = self.list_area.widget()
        at_once = len(new.left) + len(new.made) <= CARDS_AT_ONCE
        start = time.monotonic()
        while new.left:
            s = new.left.popleft()
            if isinstance(s, Voice):
                r = VoiceRow(s, self, body)
                r.set_where("", s.created)   # (its kind starts its second line)
            elif getattr(s, "kind", "") == "overlay":
                from soundboard.features.store.storeoverlays import OverlayRow
                r = OverlayRow(s, self, body)
                r.set_where("", s.created)
            else:
                r = SoundRow(s, self, body)
                r.set_where(store.cat_name(s.cat), s.created)
            new.made.append(r)
            full, small = self._card_need(r)
            new.need = (max(new.need[0], full), max(new.need[1], small))
            if not at_once and time.monotonic() - start >= CARDS_SLICE_S:
                break
        if not new.left:
            self._cards_made(new)
            return
        if self.msg_bar.isVisibleTo(self.message):
            self.msg_bar.setValue(len(new.made))
        QTimer.singleShot(0, self, lambda: self._make_cards(new))

    def _drop_new_cards(self):
        """A list still being made, no longer wanted."""
        new, self._new_cards = self._new_cards, None
        if new is not None:
            for r in new.made:
                r.hide()
                r.deleteLater()

    def _cards_made(self, new: _NewCards):
        self._new_cards = None
        self.msg_bar.hide()
        busy.set_busy(self.btn_more, False)
        # (Show more keeps what the cards shown measured, if that's known still)
        had = None if new.replace else self._need
        known = new.replace or had is not None
        if new.replace:
            self._clear()
        self._offset += len(new.made)
        self._rows.extend(new.made)
        self.btn_more.setVisible(new.more)
        if not self._rows:
            if self.search.text().strip():
                self._say("search", _("Nothing matches"), _("Try other words."))
            elif self._mode == "voices" and self._kind:
                self._say("search", _("Nothing matches"), "", _("All"), lambda: self.set_kind(""))
            elif self._mode == "voices":
                if store.is_down():   # (no Share button while it's down)
                    self._say("voice", _("No voices here yet"), store.down_share())
                else:
                    self._say("voice", _("No voices here yet"),
                              _("Be the first: share a voice you made."), _("Share a voice"),
                              self.share_voice)
            elif self._mode == "overlays":
                if store.is_down():
                    self._say("layers", _("No layouts here yet"), store.down_share())
                else:
                    self._say("layers", _("No layouts here yet"),
                              _("Be the first: share how you laid out your overlay."),
                              _("Share a layout"), self.share_overlay)
            elif self._source and not self._cat:
                self._say("search", _("Nothing matches"), "", _("All sounds"),
                          lambda: self.set_source(""))
            elif self._cat:   # a way back to All, right here
                self._say("search", _("Nothing matches"), "", _("All"), lambda: self.set_cat(""))
            else:
                if store.is_down():   # (no Share button while it's down)
                    self._say("store", _("No sounds here yet"), store.down_share())
                else:
                    self._say("store", _("No sounds here yet"),
                              _("Be the first: share a sound you made."), _("Share a sound"),
                              self.share)
            return
        self.bun.sad = 0.0
        self.failed = False
        self._fit_buns()
        self.message.hide()
        self.stack.setCurrentWidget(self.list_area)
        if known:
            self._need = (max(had[0], new.need[0]), max(had[1], new.need[1])) if had else new.need
        self._fit_columns(force=True, measured=known)
        self._settle()
        self._follow_links()
        if new.replace:   # a new list starts at its top (_hold_rows may have moved it)
            self.list_area.verticalScrollBar().setValue(0)   # (never drawn where the old one was)
            QTimer.singleShot(0, self, self._to_top)

    def _settle(self):
        """The new cards shown and laid out before anything's drawn: left to Qt, the first
        frame or two drew them squashed on top of each other (or not yet at all)."""
        for r in self._rows:
            if r.isHidden():
                r.show()
            lay = r.layout()
            if lay is not None:
                lay.activate()
        inner = self.list_area.widget()
        body = inner.layout() if inner is not None else None
        if body is not None:
            body.activate()
            # the list as tall as its cards at once (the first list was squeezed into the
            # empty list's height until the scroll area caught up)
            QApplication.sendEvent(self.list_area, QEvent(QEvent.Type.LayoutRequest))
            body.activate()

    def _to_top(self):
        """(Where the list is now is where _hold_rows keeps it from here on.)"""
        self.list_area.verticalScrollBar().setValue(0)
        self._list_top = self.list_area.viewport().mapTo(self.window(), QPoint(0, 0)).y()

    def _clear(self):
        self._stop_preview()
        for r in self._rows:
            self._grid.removeWidget(r)
            r.hide()   # (gone now: deleteLater left bits of it under the new cards)
            r.deleteLater()
        self._rows.clear()
        self._cols = 0
        self.btn_more.hide()
        self._strip_for_list()

    def _row_alive(self, row: SoundRow) -> bool:
        return not self._closed and (row in self._rows or row in self.highlights.rows)

    # ------------------------------------------------------------------ hear and add
    def _get(self, row: SoundRow, what: str):
        """Fetch the row's file (once), then play or add it."""
        key = (row.sound.id, what)
        if key in self._busy:
            return
        self._busy.add(key)
        s = row.sound

        def run():
            try:
                fetch = sites.fetch if s.site else store.fetch
                busy.emit(self._fetched, row, (what, str(fetch(s))), "")
            except Exception as e:  # noqa: BLE001 - never a crash
                log.info("couldn't fetch store sound %s: %s", s.id, e)
                busy.emit(self._fetched, row, (what, ""), error_text(e))
        threading.Thread(target=run, daemon=True, name="store-fetch").start()

    def _on_fetched(self, row: SoundRow, got, err: str):
        what, path = got
        if what == "add" or not path:   # (a Play is loading till it's decoded)
            self._busy.discard((row.sound.id, what))
        if path and what != "add":   # Play / Play next: to the player, even if the list went
            self._load_file(row.sound, path, what)
            return
        if not self._row_alive(row):
            return
        if what == "add":
            busy.set_busy(row.btn_add, False)
        if not path:
            usage.used("store-get-failed")
            self._follow_links()
            busy.toast(self.window(), html.escape(_("Couldn't get “{name}”: {error}",
                                                    name=row.sound.name, error=err)), "error")
            return
        if what == "add":
            usage.used("store-added")
            self.bun.cheer()
            self._add_file(path)   # (the window says "Added …" itself)

    def add(self, row: SoundRow):
        self.used += 1
        if self._is_voice(row):
            assert self.voices is not None   # (only listed with them)
            said = self.voices.take(row.sound)
            usage.used("store-voice-added")
            busy.toast(self.window(), html.escape(said), "ok")
            return
        if self._is_overlay(row):
            assert self.overlays is not None
            self.overlays.take(row.sound)
            return
        if row.sound.is_link:   # downloaded from its site, as a pasted link is
            usage.used("store-added")
            self.bun.cheer()
            self._link(row.sound.link, row.sound.name, "add")
            return
        if (row.sound.id, "add") in self._busy:
            return
        busy.set_busy(row.btn_add, True)
        self._get(row, "add")

    # ------------------------------------------------------------------ votes and reports
    def vote(self, row: SoundRow, value: int):
        s = row.sound
        if (s.id, "vote") in self._busy:
            row.show_votes()   # (a click while one is on its way: shown as it was)
            return
        value = 0 if s.mine == value else value   # the same thumb again takes it back
        old = (s.up, s.down, s.mine)
        # shown at once; the store's answer puts in the real counts
        up = s.up + (value == 1) - (s.mine == 1)
        down = s.down + (value == -1) - (s.mine == -1)
        self._show_vote(s.id, (up, down, value))
        if value == 1:
            self.bun.burst(4)
        self._busy.add((s.id, "vote"))
        install = self.install()

        def run():
            try:
                if not self._is_link(row):   # (an overlay layout is voted on as a voice is)
                    from soundboard.online.services import storevoices
                    busy.emit(self._voted, row, storevoices.vote(install, s.id, value), "")
                else:
                    busy.emit(self._voted, row, store.vote(install, s.id, value), "")
            except Exception as e:  # noqa: BLE001
                busy.emit(self._voted, row, old, error_text(e))
        threading.Thread(target=run, daemon=True, name="store-vote").start()

    def _show_vote(self, sound_id: str, counts: tuple[int, int, int]):
        rows = [*self._rows, *self.highlights.rows]
        if self._new_cards is not None:
            rows.extend(self._new_cards.made)
            for s in self._new_cards.left:
                if s.id == sound_id:
                    s.up, s.down, s.mine = counts
        for row in rows:
            if row.sound.id == sound_id:
                row.sound.up, row.sound.down, row.sound.mine = counts
                row.show_votes()

    def _on_voted(self, row: SoundRow, counts, err: str):
        sound_id = row.sound.id
        self._busy.discard((sound_id, "vote"))
        if self._closed:
            return
        for _t, items, _m in self._kept.values():
            for s in items:
                if s.id == sound_id:
                    s.up, s.down, s.mine = counts
        self._show_vote(sound_id, counts)
        if not self._row_alive(row):
            return
        if err:
            busy.toast(self.window(), html.escape(_("Your vote didn't go through: {error}",
                                                    error=err)), "error")
        else:
            usage.used("store-voted")
            achievements.voted(sound_id, counts[2])

    def report_menu(self, row: SoundRow):
        m = QMenu(self)
        m.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        reasons = ((("offensive", _("It's offensive")), ("broken", _("It doesn't work")),
                    ("other", _("Something else"))) if not self._is_link(row) else
                   (("copyright", _("It's someone else's sound")),
                    ("offensive", _("It's offensive")),
                    ("broken", _("It doesn't play")),
                    ("other", _("Something else"))))
        for key, text in reasons:
            m.addAction(text, lambda k=key: self.report(row, k))
        m.popup(row.btn_report.mapToGlobal(row.btn_report.rect().bottomLeft()))

    def report(self, row: SoundRow, reason: str):
        s, install = row.sound, self.install()

        voice, layout = self._is_voice(row), self._is_overlay(row)

        def run():
            try:
                if voice or layout:
                    from soundboard.online.services import storevoices
                    storevoices.report(install, s.id, reason)
                else:
                    store.report(install, s.id, reason)
                achievements.bump("reported")
                busy.emit(self._voted, row, (s.up, s.down, s.mine), "")
            except Exception as e:  # noqa: BLE001
                busy.emit(self._voted, row, (s.up, s.down, s.mine), error_text(e))
        said = (_("Thanks: the voice will be checked.") if voice
                else _("Thanks: the layout will be checked.") if layout
                else _("Thanks: the sound will be checked."))
        busy.toast(self.window(), html.escape(said), "ok")
        threading.Thread(target=run, daemon=True, name="store-report").start()

    # ------------------------------------------------------------------ sharing
    def share(self, link: str = "", name: str = ""):
        """The Share a sound window; with `link`, on that link (a sound of yours that
        was downloaded from it)."""
        if not net.allowed(store.FEATURE):
            busy.toast(self.window(), html.escape(net.off_message(store.FEATURE)), "error")
            return
        if store.is_down():
            busy.toast(self.window(), html.escape(store.down_share()), "warn")
            return
        dlg = ShareDialog(self.install(), self, link, name)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.show()

    def share_voice(self, pick: str = ""):
        """The Share a voice window (`pick`: the one picked first, as its list shows it)."""
        if self.voices is None:
            return
        if not net.allowed(store.FEATURE):
            busy.toast(self.window(), html.escape(net.off_message(store.FEATURE)), "error")
            return
        from soundboard.features.store.storevoices import open_share
        dlg = open_share(self, self.install(), self.voices, pick)
        if dlg is not None:
            dlg.accepted.connect(lambda: self._mode == "voices" and self.reload(fresh=True))

    def share_overlay(self):
        """The Share a layout window, on the overlay's first view that was changed."""
        if self.overlays is None:
            return
        dlg = self.overlays.share(self)
        if dlg is not None:
            dlg.accepted.connect(lambda: self._mode == "overlays" and self.reload(fresh=True))
