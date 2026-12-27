"""Building the main window's Sounds page (ui/window/windowbuild.py): its toolbar, the
search box, the pads and the bars around them.

A mixin WindowBuilder inherits, so every `self.` lookup is the same as before; it runs
once, on the UI thread, while the window is made."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from soundboard import otherboards
from soundboard.i18n import _
from soundboard.sounds.library import PAD_COLORS
from soundboard.ui.kit import a11y
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.layout.responsive import SEARCH_MAX_W, SEARCH_MIN_W
from soundboard.features.sounds.linkbar import LinkBar
from soundboard.features.sounds.library.padbatch import PadSelection
from soundboard.ui.kit.panels.panel import (
    ViewToggle,
    CONTROL_H,
    Flow,
    VolumeControl,
    bar,
    vsep,
)
from soundboard.ui.kit.panels.panellayouts import CHIPS_GAP
from soundboard.ui.kit.controls.playbutton import PlayButton
from soundboard.features.sounds.overlays import overlaymenu
from soundboard.features.sounds.livedock import PILL_PAD, TEXT_PAD, LiveDock, PillRow
from soundboard.ui.kit.controls.volpresets import VolumePresetsButton
from soundboard.ui.kit.widgets import (
    DropdownMenu,
    EndMenu,
    NameAndSeek,
    PadGrid,
    SeekSlider,
    fit_placeholder,
)
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.ui.kit.controls.seek import TIME_WIDEST, CrispSlider
from soundboard.ui.kit.panels.panellabels import steady_number

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

SEARCH_WAIT_MS = 100     # typing in the search box filters the pads once it pauses this long
LINK_WAIT_MS = 400       # a link in the search box is looked up once it stays this long
PAD_SIZE_WAIT_MS = 50    # dragging Pad size re-lays the pads at most this often


class _Moved(QObject):
    """Calls `fn` (once, after the layout settles) when the watched widget moves or
    changes size."""

    def __init__(self, widget: QWidget, fn, *, layout: bool = False):
        super().__init__(widget)
        self._fn = fn
        self._layout = layout
        widget.installEventFilter(self)

    def eventFilter(self, obj, e):
        if (e.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show)
                or (self._layout and e.type() == QEvent.Type.LayoutRequest)):
            QTimer.singleShot(0, self, self._fn)
        return False


class SoundsPageBuild:
    """The Sounds page of WindowBuilder's window (``mw``)."""

    if TYPE_CHECKING:   # WindowBuilder's (Controller)
        mw: MainWindow

    def _build_sounds_page(self) -> QWidget:
        from soundboard.features.sounds.youtube.ytsearch import SearchResults
        from soundboard.core.userdata import backup
        from soundboard.features.effects.speedpitch import SpeedPitchButton
        mw = self.mw
        c = mw.cfg
        page = QWidget()
        left = QVBoxLayout(page)
        left.setContentsMargins(0, 10, 0, 0)
        mw._sounds_lay = left
        left.setSpacing(8)
        # the page's name, the search and the ways in, every control the same height
        mw.sounds_toolbar = QFrame()
        mw.sounds_toolbar.setObjectName("soundstoolbar")
        tb = QHBoxLayout(mw.sounds_toolbar)
        tb.setContentsMargins(0, 0, 0, 0)
        tb.setSpacing(8)
        title = mw.sounds_title = QLabel(_("Sounds"))
        title.setObjectName("bigtitle")
        title.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        # every way in under one button: a stray click opens a menu, not a file picker
        add = mw.btn_add = QPushButton(_("Add"))
        # the one filled button of the row: the page's main one
        add.setObjectName("soundadd")
        add.setToolTip(_("Add sounds: files, a folder, a recording or a link "
                         "(or drag files onto the window)"))
        icons.set_icon(add, "plus", "on_accent", size=16)
        am = mw._add_menu = DropdownMenu(add)
        icons.set_icon(am.addAction(_("Sound files"), mw.impctl.add_dialog), "music")
        icons.set_icon(am.addAction(_("A whole folder"), mw.impctl.add_folder_dialog), "folder")
        icons.set_icon(am.addAction(_("Record"), mw.soundctl.record_dialog), "mic")
        mw._add_link = am.addAction(_("From a link"), mw.impctl.add_from_link)
        icons.set_icon(mw._add_link, "link")
        # (Free sound packs lives in the Library menu, once)
        add.setMenu(am)
        add.setProperty("toolbarMenu", True)
        mw.search = QLineEdit()
        mw.search.setObjectName("soundssearch")
        # short, so it isn't cut to "Search sounds… …" at normal widths; the tooltip
        # has the rest
        fit_placeholder(mw.search, _("Search sounds or paste a link"), _("Search sounds"),
                        _("Search"))
        # its whole job, whatever hint fits (a narrow window shows only "Search")
        mw.search.setAccessibleName(_("Search sounds or paste a link"))
        mw._search_tip = _("Type to filter your sounds; Enter searches the web (YouTube, "
                             "TikTok, Myinstants…). Or paste a link (YouTube, SoundCloud, "
                             "TikTok, most media sites) to see it, then play or add it")
        mw.search.setToolTip(mw._search_tip)
        icons.clear_button(mw.search)
        mw.search.setMinimumWidth(SEARCH_MIN_W)   # until the window gets narrow (_init_fit)
        mw.search.setMaximumWidth(SEARCH_MAX_W)
        # typing regrids only when the pads shown change (35 ms a key with 600 pads),
        # and only once it pauses (_on_search_text); text set by the app filters at once
        mw._search_wait = QTimer(mw, singleShot=True, interval=SEARCH_WAIT_MS)
        mw._search_wait.timeout.connect(
            lambda: mw.searchctl.apply_filter(mw.search.text(), lazy=True))
        mw._search_typed = None
        mw.search.textEdited.connect(mw.searchctl._on_search_edited)
        mw.search.textChanged.connect(mw.searchctl._on_search_text)
        mw.search.returnPressed.connect(mw.searchctl.on_search_enter)
        icons.set_icon(mw.search.addAction(QIcon(), QLineEdit.ActionPosition.LeadingPosition),
                       "search",
                       "muted")
        # the web search: Enter does it; this button shows the site it goes to and picks
        # another from its menu
        # its words while there's room: a lone site logo didn't say it searches the web
        mw.btn_yt = QPushButton(_("Search online"))
        mw.btn_yt.setAccessibleName(_("Search online"))
        mw.btn_yt.setToolTip(_("Search YouTube, SoundCloud, TikTok sounds, Myinstants… for "
                                 "what's typed (or press Enter), play or add the audio"))
        icons.set_icon(mw.btn_yt, "youtube", "accent", "accent", size=18)
        # which site Enter searches: the button shows it, its menu picks another
        mw._site_menu = DropdownMenu(mw.btn_yt)
        mw.btn_yt.setMenu(mw._site_menu)
        mw.btn_yt.setProperty("toolbarMenu", True)
        more = mw.btn_more = QPushButton(_("Library"))
        more.setToolTip(_("Export your sounds and settings to a file, or import a backup or "
                          "sound pack"))
        icons.set_icon(more, "archive", size=18)
        # short on purpose: the free packs, Import ▸ and Export ▸, then the bin and the
        # folder. The app-wide bits live elsewhere: resources in Bun's menu, hotkeys
        # behind the keyboard icon on the categories' row (btn_keys).
        mm = DropdownMenu(more)
        mw._packs_act = mm.addAction(_("Free sound packs"), mw.impctl.show_packs)
        icons.set_icon(mw._packs_act, "store")
        mm.aboutToShow.connect(lambda: mw.netctl._follow_packs())
        im = mm.addMenu(_("Import"))
        icons.set_icon(im.menuAction(), "download")
        icons.set_icon(im.addAction(_("Backup or sound pack file…"), mw.impctl.import_dialog),
                       "folder")
        om = im.addMenu(_("From another soundboard"))
        icons.set_icon(om.menuAction(), "copy")
        for src in otherboards.sources():
            icons.set_icon(om.addAction(f"{src.name}…",
                                        lambda src=src: mw.impctl.import_other(src)),
                           "sounds")
        pm = mw._packs_menu = im.addMenu(_("My sound packs"))
        icons.set_icon(pm.menuAction(), "sounds")
        pm.aboutToShow.connect(lambda: mw.impctl._fill_packs_menu(pm))
        xm = mm.addMenu(_("Export"))
        icons.set_icon(xm.menuAction(), "upload")
        icons.set_icon(xm.addAction(_("Everything (sounds + settings)…"),
                                    mw.impctl.export_board), "archive")
        mw._act_export_cat = xm.addAction(_("This category…"), mw.impctl.export_category)
        icons.set_icon(mw._act_export_cat, "folder")
        mm.addSeparator()
        icons.set_icon(mm.addAction(_("Recently deleted sounds"), mw.rmctl.show_deleted), "trash")
        icons.set_icon(mm.addAction(_("Open the sounds folder"), mw.impctl.open_sounds_folder),
                       "folder")   # here too, for when the window's too narrow for its button
        mm.aboutToShow.connect(lambda: (
            mw._act_export_cat.setEnabled(bool(mw.cfg.category)),
            pm.menuAction().setVisible(bool(backup.packs()))))
        more.setMenu(mm)
        more.setProperty("toolbarMenu", True)
        mw.btn_bin = QPushButton()
        mw.btn_bin.setToolTip(_("Sounds you removed: bring them back, exactly as they were"))
        icons.set_icon(mw.btn_bin, "trash")
        mw.btn_bin.clicked.connect(mw.rmctl.show_deleted)
        mw.btn_folder = QPushButton(_("Sounds folder"))
        mw.btn_folder.setToolTip(_("Open the folder your sounds are kept in. Sound files you "
                                     "drag into it join the board by themselves."))
        icons.set_icon(mw.btn_folder, "folder", size=18)
        mw.btn_folder.clicked.connect(mw.impctl.open_sounds_folder)
        mw.rmctl._label_bin()
        # the in-game overlay: open it, its builder, switch its preset
        mw.btn_overlay = QPushButton(_("Overlay"))
        mw.btn_overlay.setAccessibleName(_("In-game overlay"))
        mw.btn_overlay.setToolTip(_("In-game overlay: open it or switch its preset")
                                  + "\n" + _("Overlay builder"))
        icons.set_icon(mw.btn_overlay, "gamepad", size=18)
        mw.btn_overlay.setFixedHeight(CONTROL_H)   # as wide as its word in the theme's font
        mw.btn_overlay.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        om = mw._overlay_menu = EndMenu(mw.btn_overlay)
        om.aboutToShow.connect(lambda: overlaymenu.fill(om, mw))
        mw.btn_overlay.clicked.connect(om.pop)
        # the most-used app-wide hotkeys in one click; the full list is in Settings. At
        # the end of the categories' row, once that's built
        mw.btn_keys = QPushButton()
        mw.btn_keys.setObjectName("iconbutton")
        mw.btn_keys.setProperty("tight", True)
        mw.btn_keys.setFixedSize(CONTROL_H, CONTROL_H)
        mw.btn_keys.setAccessibleName(_("Quick hotkeys"))
        mw.btn_keys.setToolTip(_("Quick hotkeys: set the ones people use most, or open every "
                                   "hotkey in Settings"))
        icons.set_icon(mw.btn_keys, "keyboard", "muted", size=18, gap=False)
        km = mw._keys_menu = EndMenu(mw.btn_keys)
        km.aboutToShow.connect(lambda: mw.hkctl._fill_quick_hotkeys(km))
        mw.btn_keys.clicked.connect(km.pop)
        for utility in (mw.btn_folder, mw.btn_bin):
            utility.setParent(page)
            utility.hide()
        # the name, search, then (at the end) the library and Add
        tb.addWidget(title)
        tb.addSpacing(16)
        tb.addWidget(mw.search, 1)
        tb.addWidget(mw.btn_yt)
        # past SEARCH_MAX_W: the room goes here, Library and Add stay right. Made here,
        # not read back with itemAt(): that wrapper is only borrowed, and PySide can mark
        # it deleted while Qt still has the item (focuschain.py)
        spare = QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        tb.addItem(spare)
        tb.addWidget(more)
        tb.addWidget(add)
        resources = mw.btn_resources = QPushButton(parent=mw.sounds_toolbar)
        resources.setObjectName("iconbutton")
        resources.setProperty("quiet", True)
        resources.setFixedSize(32, 32)
        resources.setAccessibleName(_("Resource monitor"))
        resources.setToolTip(_("Resource monitor"))
        icons.set_icon(resources, "wave", size=18, gap=False)
        resources.clicked.connect(lambda: mw.resourcectl.show_monitor(resources))
        resources.hide()
        release = mw.btn_release_ram = QPushButton(parent=mw.sounds_toolbar)
        release.setObjectName("iconbutton")
        release.setProperty("quiet", True)
        release.setFixedSize(resources.size())
        release.setAccessibleName(_("Release RAM"))
        release.setToolTip(_("Release RAM"))
        icons.set_icon(release, "reload", size=16, gap=False)
        release.clicked.connect(mw.resourcectl.quick_release)
        release.hide()

        def place_resources():
            # Use the spare space without shrinking Search or the library tools.
            rtl = mw.isRightToLeft()
            room = spare.geometry().adjusted(12, 0, -4, 0)
            width = resources.width()
            if room.width() < width:
                resources.hide()
                release.hide()
                return
            has_room = room.width() >= 2 * width + 4
            # beside the library's buttons, not adrift after the search's
            both = 2 * width + 4 if has_room else width
            x = room.left() + both - width if rtl else room.right() + 1 - both
            y = room.top() + (room.height() - resources.height()) // 2
            resources.move(x, y)
            resources.show()
            if has_room:
                release.move(x + (width + 4) * (-1 if rtl else 1), y)
            release.setVisible(has_room)

        _Moved(mw.sounds_toolbar, place_resources, layout=True)
        mw.place_resources = place_resources   # (and with a new size: FitControl._refit)
        # the pads' order (as dragged, A-Z, newest, most played)
        mw.btn_view = QPushButton()
        mw.btn_view.setAccessibleName(_("Sort by"))
        vm = DropdownMenu(mw.btn_view)
        vm.setToolTipsVisible(True)
        vm.aboutToShow.connect(lambda: mw.padctl._fill_view_menu(vm))
        mw.btn_view.setMenu(vm)
        mw.btn_view.setProperty("toolbarMenu", True)
        mw.padctl._label_view()
        # how the pads show, on the categories' row over them
        def short_sep() -> QFrame:
            line = vsep()
            line.setFixedHeight(20)
            return line

        view = mw.view_tools = QWidget()
        view.setObjectName("viewtools")
        vt = QHBoxLayout(view)
        vt.setContentsMargins(0, 0, 0, 0)
        vt.setSpacing(4)
        vt.addWidget(mw.btn_overlay)
        vt.addWidget(mw.btn_keys)
        vt.addWidget(mw.btn_view)
        vt.addSpacing(4)
        vt.addWidget(short_sep())
        vt.addSpacing(4)
        # cards or a list, the same switch as the Apps and Voice tabs
        mw.pad_view_toggle = ViewToggle(c.pad_view, _("Sounds"), quiet=True)
        mw.pad_view_toggle.changed.connect(mw.padctl.set_pad_view)
        vt.addWidget(mw.pad_view_toggle)

        # Creation actions have their own surfaces; library tools stay quiet.
        for b in (mw.btn_folder, more, mw.btn_bin, mw.btn_overlay, mw.btn_keys,
                  mw.btn_yt, mw.btn_view):
            b.setProperty("quiet", True)
        size = QSlider(Qt.Orientation.Horizontal)
        size.setRange(110, 240)
        c.pad_width = min(max(c.pad_width, 110), 240)   # the pads are built with it next
        size.setValue(c.pad_width)
        size.setMinimumWidth(196)
        size.setAccessibleName(_("Card size"))
        size.setToolTip(_("Card size"))
        # a drag re-lays every pad at most every PAD_SIZE_WAIT_MS, not on each step
        mw._pad_size_wait = QTimer(mw, singleShot=True, interval=PAD_SIZE_WAIT_MS)
        mw._pad_size_wait.timeout.connect(lambda: mw.set_pad_width(size.value()))
        size.valueChanged.connect(lambda _v: mw._pad_size_wait.isActive()
                                  or mw._pad_size_wait.start())
        no_wheel(size)
        # the size on the row itself while there's room, the same as the picker's slider
        inline = mw.size_inline = QWidget()
        il = QHBoxLayout(inline)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(10)
        il.addSpacing(4)
        il.addWidget(short_sep())
        words = QLabel(_("Card size"))
        words.setObjectName("cardsize")
        il.addWidget(words)
        slide = mw.size_slider = CrispSlider(Qt.Orientation.Horizontal)
        slide.tone = "accent_text"
        slide.setRange(110, 240)
        slide.setValue(size.value())
        slide.setFixedWidth(96)
        slide.setAccessibleName(_("Card size"))
        slide.setToolTip(_("Card size"))
        no_wheel(slide)
        slide.valueChanged.connect(size.setValue)
        size.valueChanged.connect(slide.setValue)
        il.addWidget(slide)
        inline.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        vt.addWidget(inline)
        # the list's row size, and the cards' where the row has no room for the slider
        picker = mw.btn_size = QPushButton()
        picker.setObjectName("iconbutton")
        picker.setProperty("quiet", True)
        picker.setFixedSize(CONTROL_H, CONTROL_H)
        icons.set_icon(picker, "sliders", size=18, gap=False)
        vt.addWidget(picker)
        cards = mw._cards_menu = EndMenu(picker)
        panel = QWidget()
        box = QVBoxLayout(panel)
        box.setContentsMargins(14, 8, 14, 8)
        heading = QHBoxLayout()
        heading.addWidget(QLabel(_("Card size")), 1)
        value = steady_number(QLabel(str(size.value())), "240")
        heading.addWidget(value)
        box.addLayout(heading)
        box.addWidget(size)
        size.valueChanged.connect(lambda v: value.setText(str(v)))
        action = QWidgetAction(cards)
        action.setDefaultWidget(panel)
        cards.addAction(action)
        mw._card_slider = size
        rows = mw._rows_menu = EndMenu(picker)
        rows.aboutToShow.connect(lambda: mw.padctl._fill_rows_menu(rows))

        def open_size():
            if mw.cfg.pad_view == "list":
                rows.pop()
            else:
                cards.pop()
                size.setFocus(Qt.FocusReason.PopupFocusReason)

        picker.clicked.connect(open_size)
        mw.padctl._label_size()
        for b in (add, mw.btn_yt, mw.btn_folder, more, mw.btn_bin, mw.btn_view, mw.search):
            b.setFixedHeight(CONTROL_H)
        # held in a row whose margins make the toolbar span exactly the pads below it
        # (_fit_toolbar): its edges line up with the first and last card
        hold = mw._toolbar_hold = QWidget()
        hl = QVBoxLayout(hold)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(8)
        hl.addWidget(mw.sounds_toolbar)
        # a narrow window: the search on a line of its own (stack_toolbar)
        line = QWidget()
        sl = QHBoxLayout(line)
        sl.setContentsMargins(0, 0, 0, 0)
        line.hide()
        hl.addWidget(line)

        def stack_toolbar(on: bool):
            if on == (not line.isHidden()):
                return
            typing = mw.search.hasFocus()
            (tb if on else sl).removeWidget(mw.search)
            if on:
                sl.addWidget(mw.search, 1)
            else:
                tb.insertWidget(tb.indexOf(mw.btn_yt), mw.search, 1)
            line.setVisible(on)
            mw.search.show()
            if typing:
                mw.search.setFocus()

        mw.stack_toolbar = stack_toolbar
        left.addWidget(hold)
        mw.cat_bar = mw.catctl._build_categories()
        mw.catctl.add_end(view)
        # Tab goes along the first row, the categories, then the view controls
        chain = (mw.search, mw.btn_yt, more, add, mw.catctl.cat_tabs, mw.catctl.btn_cat_add,
                 mw.btn_overlay, mw.btn_keys, mw.btn_view,
                 *mw.pad_view_toggle.buttons.values(), slide, picker)
        for one, two in zip(chain, chain[1:]):
            QWidget.setTabOrder(one, two)
        left.addWidget(mw.cat_bar)
        mw.linkbar = LinkBar(
            mw.engine, c, lambda: PAD_COLORS[len(mw.cfg.sounds) % len(PAD_COLORS)],
            lambda: {m.fingerprint: m.name for m in mw.cfg.sounds if m.fingerprint})
        mw.linkbar.sound_ready.connect(mw.soundctl.on_downloaded)
        mw.linkbar.already_have.connect(mw._show_existing)
        mw.linkbar.played.connect(mw.searchctl.on_link_played)
        mw.linkbar.board_busy = mw.playctl._board_song_playing
        mw.linkbar.make_way = mw.playctl.repeat_makes_way
        mw.linkbar.picture_for = lambda url: mw.ytresults.thumb_for(url)   # (made below)
        mw.linkbar.up_next_changed.connect(
            lambda *__: mw.playctl._update_chips(mw.engine.playing()))
        # a link in the search box shows as a result card (nothing downloads until Play / Add)
        mw._link_wait = QTimer(mw, singleShot=True, interval=LINK_WAIT_MS)
        mw._link_wait.timeout.connect(mw.searchctl._show_link)
        mw.linkbar.link_changed.connect(mw.searchctl._on_link_changed)
        mw.linkbar.links_changed.connect(mw.searchctl._on_links_changed)
        left.addWidget(mw.linkbar)
        mw.ytresults = SearchResults()
        mw.ytresults.play.connect(lambda r: mw.searchctl._from_youtube(r, play=True))
        mw.ytresults.preview.connect(mw.searchctl._preview)
        mw.ytresults.add.connect(lambda r: mw.searchctl._from_youtube(r, play=False))
        mw.ytresults.add_all.connect(mw.searchctl.add_all)
        mw.linkbar.done.connect(lambda url, kind, ok: mw.ytresults.mark(url, kind, ok))
        mw.linkbar.progress.connect(mw.ytresults.progress)
        left.addWidget(mw.ytresults, 1)

        mw.grid = PadGrid()
        mw.grid.pad_w = c.pad_width
        mw.grid.listed = c.pad_view == "list"
        mw.grid.row_size = c.list_rows
        mw.grid._spacing()
        mw.grid.tab_after = picker   # Tab: categories, the view controls, pads, player bar
        mw.grid.reorder.connect(mw.soundctl.on_reorder)
        # queued: the import (and any question it asks) runs after the drop returns,
        # so Explorer isn't frozen until a dialog is answered
        mw.grid.files_dropped.connect(mw.impctl.import_files,
                                        Qt.ConnectionType.QueuedConnection)
        mw.grid.image_dropped.connect(mw.padctl.set_picture, Qt.ConnectionType.QueuedConnection)
        # an empty board's buttons (a new player's first sound)
        mw.grid.get_sounds.connect(lambda: mw.impctl.show_packs())
        mw.grid.add_files.connect(lambda: mw.impctl.add_dialog())
        mw.grid.can_get = mw.netctl.packs_reachable
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(mw.grid)
        scroll.verticalScrollBar().valueChanged.connect(mw.transctl._scroll_background_board)
        mw._pad_scroll = scroll
        a11y.scroll_stop(scroll, _("Your sounds"))   # the pads are the Tab stops
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        # the pads fit the width
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left.addWidget(scroll, 1)
        scroll.verticalScrollBar().rangeChanged.connect(lambda *_r: mw.fitctl._fit_toolbar())
        mw.grid.laid_out.connect(mw.fitctl._fit_toolbar)
        mw.fitctl._fit_toolbar()
        mw._pads_home = (left, left.indexOf(scroll))   # the mini player borrows it
        mw.ytresults.closed.connect(scroll.show)   # the results take the pads' place
        mw.ytresults.closed.connect(mw.catctl._cat_row.show)   # ...and the categories' row
        mw.ytresults.closed.connect(mw.searchctl._results_closed)
        mw.ytresults.fill_site_menu(mw._site_menu)
        mw.ytresults.source_changed.connect(mw.searchctl._on_site_picked)
        mw._pads_scroll = scroll
        # ---- "3 selected · Colour · Volume · Delete": Ctrl / Shift+click picks pads
        mw.selection = PadSelection(mw, scroll)
        left.addWidget(mw.selection.bar)
        mw._sounds_left = left   # Live controls go under it (LiveDock, with the player bar)
        # Ctrl+V anywhere on the page (a text box keeps its own): a copied clip from
        # the Apps tab's editor becomes a sound; a copied picture goes on the selected
        # pad (or the picked ones)
        # a click on the page's bare parts lands here
        page.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        page.setAccessibleName(_("Sounds"))   # (a screen reader says it when it has the focus)
        paste = QShortcut(QKeySequence.StandardKey.Paste, page)
        paste.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        paste.activated.connect(mw.padctl.paste_picture)
        # Ctrl+F anywhere on the page: into the search box
        find = QShortcut(QKeySequence.StandardKey.Find, page)
        find.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        find.activated.connect(mw.searchctl.focus_search)

        # ---- "now playing" chips: every sound playing, so each can be stopped (■) or
        # taken into the player (name) without clicking its pad, which would restart it
        mw.playing_row = QWidget()
        # the playing chips wrap onto more lines: one line of four overlapping sounds'
        # chips (~900 px) turned a narrower window into the mini player, and every
        # playing sound must stay reachable, so none are left out. Up next is one chip
        # after them, its list a pop-up (upnext.py)
        mw._chips_hl = Flow(mw.playing_row, gap=CHIPS_GAP)
        mw._chips = {}
        mw._chip_ids = ()
        mw._up_next_chip = None     # the row's Up next chip, when anything waits
        mw._up_next_popup = None    # its list, made the first time it's opened
        _Moved(mw.playing_row, mw.playctl._fit_up_next)
        mw.playing_row.hide()   # (placed over the player bar, on every tab: _build)


        f, th = bar((12, 8, 12, 8))
        mw.btn_pp = PlayButton()
        mw.btn_pp.setObjectName("transport_play")
        mw.btn_pp.setAccessibleName(_("Play / pause"))
        mw.btn_pp.clicked.connect(mw.playctl.toggle_play_pause)
        mw._pp_icon = None
        mw.btn_st = QPushButton()
        mw.btn_st.setObjectName("transport_stop")
        mw.btn_st.setAccessibleName(_("Stop"))
        mw.btn_st.clicked.connect(mw.playctl.stop_current)
        icons.set_icon(mw.btn_st, "stop", size=16)
        mw.btn_skip = QPushButton()
        mw.btn_skip.setObjectName("transport_stop")   # the same quiet square as ■
        mw.btn_skip.setAccessibleName(_("Skip to the next sound in Up next"))
        mw.btn_skip.clicked.connect(mw.playctl.skip_next)
        icons.set_icon(mw.btn_skip, "next", size=16)
        for b in (mw.btn_pp, mw.btn_st, mw.btn_skip):
            b.setFixedSize(CONTROL_H, CONTROL_H)
        mw.np_name = QLabel(_("Pick a sound"))
        mw.np_name.setToolTip(_("Select a sound pad to use these playback controls."))
        mw.np_name.setTextFormat(Qt.TextFormat.PlainText)   # sound names are user / web text
        # the row's height, set by its buttons; its width follows the text inside
        # NameAndSeek, which never asks the page for a new layout (the name changes
        # with every pad press, and a relayout repainted every pad on the board)
        mw.np_name.setFixedHeight(CONTROL_H)
        mw.np_name.setStyleSheet("font-weight:600;")
        mw.seek = SeekSlider(Qt.Orientation.Horizontal)
        mw.seek.setRange(0, 1000)
        mw.seek.setObjectName("seek")
        mw.seek.sliderPressed.connect(lambda: setattr(mw.playctl, "_seeking", True))
        mw.seek.sliderReleased.connect(mw.playctl.do_seek)
        mw.seek.valueChanged.connect(mw.playctl._seek_preview)
        no_wheel(mw.seek)
        mw.np_time = QLabel("")   # blank until a sound is picked: "0:00 / 0:00" said nothing
        # room for a long sound's "75:12 / 112:40", measured again in each theme's font:
        # measured once in the default font, a Consolas theme cut "17:40" to "7:40"
        steady_number(mw.np_time, TIME_WIDEST)
        mw.np_time.setObjectName("muted")
        mw.np_time.hide()   # until there is a time to show (_set_np_time)
        th.addWidget(mw.btn_pp)
        th.addWidget(mw.btn_st)
        th.addWidget(mw.btn_skip)
        mw._name_seek = NameAndSeek(mw.np_name, mw.seek, 190)
        th.addWidget(mw._name_seek, 1)
        th.addWidget(mw.np_time)
        # only for a pad made from a video (soundboard.sounds.boards.videos): shows it in step
        mw.btn_video = QPushButton(_("Video"))
        mw.btn_video.setToolTip(_("Watch this sound's video while it plays. The sound still "
                                    "goes out as normal; the video is only for you."))
        icons.set_icon(mw.btn_video, "video", size=16)
        mw.btn_video.clicked.connect(mw.transctl.show_video)
        mw.btn_video.hide()
        mw._video_for = ("", None)   # (sid, its video)
        mw._video_asking = None   # the sound whose video a thread looks up
        mw.video_found.connect(mw.transctl._video_found)
        mw.board_read.connect(mw.impctl._board_read)
        mw._video_win = None   # ui/videowindow.VideoWindow, made on first use
        th.addWidget(mw.btn_video)
        mw.speed_btn = SpeedPitchButton(
            "sounds", _("Changes every sound while it plays. Save as new pad keeps it "
                        "as a pad of its own."), inline=True)
        # its header is the player card's top line; open, its panel floats over the pads
        mw.live_dock = LiveDock(mw.speed_btn)
        mw.speed_btn.dock = mw.live_dock
        mw.live_dock.reveal = lambda: mw.tabs.setCurrentWidget(mw.sounds_page)
        # over the pads; over the categories too only when it needs the room
        mw.live_dock.float_over(page, mw._pad_scroll, mw.sounds_toolbar)
        mw.speed_btn.changed.connect(mw.editctl.speed_changed)
        mw.speed_btn.fx_changed.connect(mw.editctl.fx_changed)
        mw.speed_btn.opening.connect(mw.editctl.pad_opening)   # the playing pad's own
        mw.speed_btn.closed.connect(mw.editctl.pad_closed)
        mw.speed_btn.save_new.connect(lambda: mw.editctl.save_live_copy())
        # as tall as Repeat beside it and the player's other buttons, in the same box: a
        # small pill next to a big square read as two different kinds of thing
        mw.speed_btn.setObjectName("playerspeed")
        mw.speed_btn.setFixedHeight(CONTROL_H)
        pair = QHBoxLayout()   # the two side by side, closer than the bar's other gaps
        pair.setSpacing(4)
        pair.addWidget(mw.speed_btn)
        # Repeat by the speed, one click away: the player's song loops, and so does
        # each song that takes its place, until it's turned off
        mw.btn_repeat = QPushButton()
        mw.btn_repeat.setCheckable(True)
        mw.btn_repeat.setFixedSize(CONTROL_H, CONTROL_H)
        tip = _("Repeat: the song playing starts again each time it ends, and so does each "
                "song you play after it, until you turn Repeat off")
        mw.btn_repeat.setToolTip(tip)
        mw.btn_repeat.setAccessibleName(_("Repeat"))
        icons.set_icon(mw.btn_repeat, "repeat", checked_color="on_accent", size=18)
        mw.btn_repeat.toggled.connect(mw.playctl.set_repeat)
        pair.addWidget(mw.btn_repeat)
        # Overlap, the whole board at once: a Solo sound plays over the others instead
        # of stopping them (a pad's own On press still says it for that one pad)
        mw.btn_overlap = QPushButton(_("Overlap"))
        mw.btn_overlap.setCheckable(True)
        mw.btn_overlap.setChecked(c.overlap_sounds)
        mw.btn_overlap.setFixedHeight(CONTROL_H)
        # never squeezed under its word ("Überl…"): the fitter takes the word away instead
        mw.btn_overlap.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        mw.btn_overlap.setToolTip(_("Overlap: sounds play over each other instead of "
                                    "stopping the one playing. Looping sounds always "
                                    "keep playing under the others."))
        mw.btn_overlap.setAccessibleName(_("Overlap"))
        icons.set_icon(mw.btn_overlap, "layers", checked_color="on_accent", size=18)
        mw.btn_overlap.toggled.connect(mw.playctl.set_overlap)
        pair.addWidget(mw.btn_overlap)
        th.addLayout(pair)
        sep = vsep()
        sep.setFixedHeight(20)
        th.addWidget(sep)
        # what it changes said where it shows: people took it for their headphones' volume
        # (that's "My headphones" in the levels strip; the send path uses sound_vol only)
        vol_tip = _("How loud others hear your sounds (and your stream). Your own "
                    "headphones have their own volume: My headphones, at the bottom. "
                    "Type up to 1000% in the box.")
        vol_icon = QLabel(_("Sounds for others"))
        vol_icon.setObjectName("decktitle")
        vol_icon.setToolTip(vol_tip + "\n" + _("Double-click to rename it."))
        th.addWidget(vol_icon)
        mw.vol_sound = VolumeControl(c.sound_vol, tip=vol_tip)
        # on the title, as a dropdown's ▾: after the % box it sat 80 px off (the box is
        # as wide as "1000%"). Quiet / Normal / Max, an exact %
        mw.vol_presets = VolumePresetsButton(mw.vol_sound, _("Sounds for others"))
        mw.vol_presets.attach_title(vol_icon, c.sound_vol_name,
                                    lambda n: mw.set_option("sound_vol_name", n))
        th.addWidget(mw.vol_presets)
        mw.vol_sound.changed.connect(lambda v: mw.set_option("sound_vol", v))
        mw.vol_sound.changed.connect(lambda v: mw.playctl.sound_volume_changed(v))
        # no wider than its slider and %: the spare room goes beside the bar's groups
        mw.vol_sound.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        mw.vol_sound.slider.tone = "accent_text"
        th.addWidget(mw.vol_sound)
        mw.chk_monitor = QCheckBox(_("Hear it myself"))
        mw.chk_monitor.setChecked(c.monitor_sounds)
        mw.chk_monitor.toggled.connect(lambda b: mw.set_option("monitor_sounds", b))
        th.addWidget(mw.chk_monitor)
        for q in (mw.btn_st, mw.btn_skip, mw.speed_btn, mw.btn_repeat, mw.btn_overlap):
            q.setProperty("footquiet", True)   # plain icons on the foot's panel
        mw._transport_vol = (sep, vol_icon, mw.vol_sound, mw.vol_presets)
        # under the tabs, not in this page: the other tabs show it too while a sound
        # plays, so it can be paused or stopped from anywhere (_show_transport)
        # Live controls (Sounds tab only) and what's playing (when it says more than the
        # player does) over the player, on the foot's panel with the levels (FootPanel)
        f.setObjectName("transportrow")   # (the card is round it now)
        f.setStyleSheet("QFrame#transportrow { background:transparent; border:none; }")
        card = QFrame()
        card.setObjectName("transport")
        theme.vary_texture(card)
        cv = QVBoxLayout(card)
        cv.setContentsMargins(0, 2, 0, 0)
        cv.setSpacing(0)
        # the card's top line: two pills side by side, Live controls (Sounds tab only)
        # and Now playing beside it, or under it in a narrow window (livedock.PillRow)
        top = QWidget()
        PillRow(top, mw.live_dock, mw.playing_row)
        # (Flow keeps no margins of its own)
        mw.playing_row.setContentsMargins(TEXT_PAD, PILL_PAD, PILL_PAD, PILL_PAD)
        cv.addWidget(top)
        cv.addWidget(f)
        mw.transport = card
        mw._player_row = f   # (footpanel.FootPanel: its panel starts there)
        mw.playctl._set_pp_icon("play")
        return page
