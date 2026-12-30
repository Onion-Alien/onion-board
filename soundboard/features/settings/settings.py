"""Settings window (a page inside the main window): the dialog, its categories and search,
and the card helpers its pages share. The pages themselves are in features/settings/."""
from __future__ import annotations

import html
import logging
import math
import re
import time
from collections.abc import Callable

from PySide6.QtCore import (QElapsedTimer, QEvent, QObject, QRect, QSignalBlocker, QSize, Qt,
                            QTimer, Signal)
from PySide6.QtGui import (QColor, QFont, QIcon, QKeySequence, QPainter, QPen, QShortcut,
                           QTextLayout, QTextOption)
from PySide6.QtWidgets import (QAbstractButton, QApplication, QCheckBox, QComboBox, QDialog, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QScrollArea, QStyle, QStyledItemDelegate,
                               QStyleOptionViewItem, QTabWidget, QVBoxLayout, QWidget)
import shiboken6
from shiboken6 import isValid as qt_valid


from soundboard.ui.window import mouseback
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons
from soundboard.ui.bun.brand import onionalien
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.layout.steps import finish
from soundboard.ui.kit.panels.panel import capped
from soundboard.ui.kit.controls.wrapbutton import WrapButton
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.ui.kit.controls.wrapbutton import WrapCheck
from soundboard.features.settings import Built, _button_row as _button_row
from soundboard.features.settings.help import HelpPage
from soundboard.features.settings.audio import AudioPage
from soundboard.features.settings.appearance import AppearancePage
from soundboard.ui.kit.appearance.themecards import ThemeCard, ThemeGrid as ThemeGrid
from soundboard.ui.kit.layout.steadyscroll import sided
from soundboard.features.sounds.overlays.overlaypad import PadWatch
from soundboard.features.settings.keys import (KeysPage, HOTKEY_ACTIONS as HOTKEY_ACTIONS,
                                         HotkeyDialog as HotkeyDialog, pretty_key as pretty_key)
from soundboard.features.settings.general import GeneralPage
from soundboard.features.settings.connection import ConnectionPage
from soundboard.features.settings.privacy import PrivacyPage
from soundboard.features.settings.storage import StoragePage
from soundboard.features.settings.achievements import AchievementsPage
from soundboard.features.settings.addons import AddonsPage
from soundboard.features.settings.heading import Heading, _BackArrow, _Mark
from soundboard.features.settings.pagelayout import (SectionsButton, SettingsPage, info_fold,
                                                      open_folds)
from soundboard.ui.rail.railsizes import ICON as RAIL_ICON

log = logging.getLogger(__name__)

# a search moves off the page you're on when another says the words this many times as often
BUSIER = 3


# Settings > About. The note is the author's own words, kept casual on purpose.
NOTE = _("No ads, no account, no spying, free forever. Found a bug? Tell me. Have fun."
         "\n\nOnionAlien")


def _lines(text: str, font: QFont, width: int) -> tuple[list[str], float]:
    """`text` in lines of up to `width` px, between words where it can, and their height
    (more than the font's own where another font has the letters, as in Thai)."""
    layout = QTextLayout(text, font)
    layout.setTextOption(_WRAP)
    out, high = [], 0.0
    raw = text.encode("utf-16-le")      # (a line's places are UTF-16 ones)
    layout.beginLayout()
    while (line := layout.createLine()).isValid():
        line.setLineWidth(max(1, width))
        at = line.textStart()
        out.append(raw[2 * at:2 * (at + line.textLength())].decode("utf-16-le").strip())
        high += line.height()
    layout.endLayout()
    return out, high


_WRAP = QTextOption()
_WRAP.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)


class _Row(QStyledItemDelegate):
    """A category row. Narrow, it's an icon with no name: the icon goes in the middle
    of its highlight (the style put it at the left, with twice the room on its right).
    A name too long for one line goes on in a second, in a taller row."""
    SCROLL_GAP = 8
    AFTER = 0       # px kept free after the name
    ROOM = 14       # px over and under a name of two lines, together

    def _off_bar(self, opt: QStyleOptionViewItem):
        """Keep the row's highlight, hover and contents clear of the scroll bar."""
        opt.rect = opt.rect.marginsRemoved(sided(opt.widget, 0, 0, self.SCROLL_GAP, 0))

    def _text_box(self, opt: QStyleOptionViewItem) -> QRect:
        """Where the style writes the name in `opt.rect`."""
        style = opt.widget.style()
        edge = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, opt, opt.widget) + 1
        return style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt,
                                    opt.widget).adjusted(edge, 0, -edge, 0)

    def _named(self, option, index, width: int) -> tuple[list[str], float]:
        """The row's name in the lines it takes in a row `width` px wide, and their height."""
        opt = QStyleOptionViewItem(option)
        opt.rect = QRect(0, 0, width - self.SCROLL_GAP, 38)
        return _lines(index.data(Qt.ItemDataRole.DisplayRole), opt.font,
                      self._text_box(opt).width() - self.AFTER)

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if option.text:
            lines, _high = self._named(option, index, option.widget.viewport().width())
            option.text = "\u2028".join(lines)

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        if opt.text:
            # tall enough for the room beside the scroll bar, whether it shows or not: the
            # rows don't move as it comes and goes
            view = opt.widget
            assert isinstance(view, QListWidget)
            lines, high = self._named(
                opt, index, view.width() - view.verticalScrollBar().sizeHint().width())
            if len(lines) > 1:
                size.setHeight(max(size.height(), math.ceil(high) + self.ROOM))
        return size

    def paint(self, painter: QPainter, option, index):
        option = QStyleOptionViewItem(option)
        # Icon-only rows too: the icon is centred in this smaller painted area.
        self._off_bar(option)
        if index.data(Qt.ItemDataRole.DisplayRole):
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        icon = QIcon(opt.icon)   # (a copy: opt.icon is the option's own, blanked next)
        size = QSize(opt.decorationSize)
        opt.icon = QIcon()
        opt.features &= ~QStyleOptionViewItem.ViewItemFeature.HasDecoration
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        box = QStyle.alignedRect(opt.direction, Qt.AlignmentFlag.AlignCenter,
                                 size, opt.rect)
        icon.paint(painter, box, Qt.AlignmentFlag.AlignCenter,
                   QIcon.Mode.Selected if selected else QIcon.Mode.Normal)


class _AdvancedRow(_Row):
    """The Show advanced row: a clear gap over it with a thin line across, so the
    everyday pages above read as their own group. Only the row under the gap
    highlights. After the name an arrow, as on every fold: closed or open."""
    GAP = 28
    ARROW = 12
    AFTER = ARROW + 6
    open = False

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setHeight(size.height() + self.GAP)
        return size

    def paint(self, painter: QPainter, option, index):
        line = QColor(theme.tokens().get("border", "#444"))
        y = option.rect.top() + self.GAP // 2
        painter.save()
        painter.setPen(QPen(line, 1))
        painter.drawLine(option.rect.left() + 8, y, option.rect.right() - 8, y)
        painter.restore()
        option.rect.setTop(option.rect.top() + self.GAP)
        super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self._off_bar(opt)
        self.initStyleOption(opt, index)
        if not opt.text:
            return
        rtl = opt.direction == Qt.LayoutDirection.RightToLeft
        box = self._text_box(opt)
        words = max(opt.fontMetrics.horizontalAdvance(t) for t in opt.text.split("\u2028"))
        x = (box.right() + 1 - words - self.AFTER if rtl
             else box.left() + words + self.AFTER - self.ARROW)
        name = "fold_open" if self.open else "fold_back" if rtl else "fold"
        icons.icon(name, "muted").paint(
            painter, QRect(x, box.center().y() - self.ARROW // 2 + 1, self.ARROW, self.ARROW))


class SettingsDialog(QDialog, Built):
    """All settings in one place. `mw` is the MainWindow; changes apply immediately."""
    CARD_MARGINS = (14, 12, 14, 14)
    HEAD_ROOM = 26   # an ⓘ with its edge: cards side by side line up, with one or without


    # narrower than this, the categories are icons only and the search box goes over
    # the page (the list and box took 212 px of a 440 px window)
    NARROW_W = 640
    TITLE_COG = 18   # the heading's cog, px
    PAGE_TOP = 18    # the pages start this far down: where a tab's do (its 10 + 8)
    # (the arrow is moved by _level_icons; a click shows no ring round it, Tab still does)
    BACK_SIZE = 24
    BACK_STYLE = ("QPushButton { padding:0px; border-radius:6px; }"
                  "QPushButton:pressed { border-color:transparent; }")

    # the row between the everyday pages and the rest: Show advanced / Hide advanced.
    # It has an empty page of its own, so a row is still its page's tab index.
    ADVANCED = "advanced"
    _search_moves = False   # the search box is moving the page (not counted)
    _made = False       # every part is in (it can be resized while it's made in pieces)
    _resized = False    # ...and was: fitted to its width once it's made

    def __init__(self, mw, page: str = "audio", lazy: bool = False, count: bool = True,
                 steps: bool = False):
        """A page in the main window, in place of the tabs (SettingsControl.open_settings),
        never a window of its own. `lazy`: build only `page` now and each other page
        the first time it's shown. Building all twelve under the app's style sheet took
        a second or two on every click of the cog; the tests build them all at once.
        `count`: a page shown counts as used (usage.py); off for one made ahead at start,
        until it's really opened (SettingsControl.open_settings sets `counting`).
        With `steps`, only begun: the rest is made a piece at a time by driving
        `build_steps` (kit.steps, SettingsControl.show_settings)."""
        super().__init__(mw)
        self.counting = count
        self.build_steps = self._build(mw, page, lazy)
        if not steps:
            finish(self.build_steps)
            del self.build_steps

    def _build(self, mw, page: str, lazy: bool):
        # The pages (soundboard/features/settings), before anything builds one.
        self.help = HelpPage(self)
        self.audio = AudioPage(self)
        self.appearance = AppearancePage(self)
        self.keys = KeysPage(self)
        self.general = GeneralPage(self)
        self.connection = ConnectionPage(self)
        self.privacy = PrivacyPage(self)
        self.storage = StoragePage(self)
        self.addons = AddonsPage(self)
        self.achievements = AchievementsPage(self)
        self.heading = Heading(self)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName("settingspage")   # the window's own background
        self.mw = mw
        self._caps_cache: dict[tuple, float] = {}   # (_caps_mid)
        if hasattr(mw, "tab_switched"):
            mw.tab_switched.connect(self._tab_switched)
        self.setWindowTitle(_("Settings"))
        lay = QHBoxLayout(self)
        # the main window's body has the side margins and none on top under Settings:
        # the heading rises level with the rail's name (_level_with_rail) and the pages
        # start PAGE_TOP down, where a tab's do
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.category_title = QLabel()
        self.category_title.setObjectName("pagetitle")
        self.category_title.setTextFormat(Qt.TextFormat.PlainText)
        self.category_title.setWordWrap(True)
        self.sections = SectionsButton(self)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.hk_buttons: dict[str, list[QPushButton]] = {}
        self.pad_resets: dict[str, QPushButton] = {}
        self.padwatch = PadWatch(self, mw)
        # what most people change first; the rest waits behind Show advanced
        pages = (("audio", _("Audio"), "volume", self.audio._audio),
                 ("hotkeys", _("Hotkeys"), "keyboard", self.keys._hotkeys),
                 ("overlay", _("Overlay"), "gamepad", self.keys._overlay),
                 ("appearance", _("Appearance"), "palette", self.appearance._appearance),
                 ("general", _("General"), "settings", self.general._general),
                 ("storage", _("Storage"), "archive", self.storage._storage),
                 ("tabs", _("Tabs"), "sounds", self._tabs),
                 ("about", _("About"), "star", self.help._about),
                 (self.ADVANCED, _("Show advanced"), "sliders", None),
                 ("remote", _("Remote"), "cable", self.addons._remote),
                 ("help", _("Add-ons"), "plus", self.help._help),
                 ("updates", _("Updates"), "reload", self.connection._updates),
                 ("data", _("Data && quality"), "wave", self.privacy._data),
                 ("privacy", _("Privacy && security"), "shield", self.privacy._privacy),
                 ("connection", _("Connection"), "radio", self.connection._connection),
                 ("achievements", _("Achievements"), "trophy", self.achievements._achievements))
        self.categories = QListWidget()
        self.categories.setObjectName("settingscategories")
        self.categories.setAccessibleName(_("Settings categories"))
        self.categories.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # in px, as BAR_SLACK: per item, the range counted rows, so on a short window
        # (1366 x 768 at 125 %) six pages sat below the list with no scroll bar
        self.categories.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.categories.setFixedWidth(196)
        self.categories.setIconSize(QSize(RAIL_ICON, RAIL_ICON))   # as the rail's tabs
        # the rows came out 1-4 px taller than the room at every window size (the last
        # row's padding), and a scroll bar showed for that: only for real overflow
        self.categories.verticalScrollBar().rangeChanged.connect(self._categories_bar)
        self._unbuilt: dict[int, Callable[[], QWidget]] = {}   # tab index -> its page's builder
        self._builders: dict[int, Callable[[], QWidget]] = {}  # every page's (mark_stale)
        self._page_attrs: dict[int, set[str]] = {}   # what each page keeps on the dialog
        self._stale: set[int] = set()   # built, to be refreshed when next shown
        self._building: set[int] = set()   # mid-build: scroll area has no widget yet
        for i, (key, title, icon, build) in enumerate(pages):
            sa = self._scroll()
            if build is not None:
                self._builders[i] = build
            if build is None:   # (the Show advanced row: nothing to show)
                self._fill(sa, QWidget())
            elif lazy and key != page:
                self._unbuilt[i] = build
            else:
                yield
                self._fill(sa, self._make(i))
                yield
            self.tabs.addTab(sa, title)
            icons.set_tab_icon(self.tabs, i, icon)
            item = QListWidgetItem(icons.icon(icon), title.replace("&&", "&"))
            item.setData(Qt.ItemDataRole.UserRole, icon)
            # (narrow: no text)
            item.setData(Qt.ItemDataRole.UserRole + 1, title.replace("&&", "&"))
            item.setSizeHint(QSize(180, 38))
            self.categories.addItem(item)
        self._category_icons()
        self.tabs.tabBar().hide()
        # the list is the tab bar now: the hidden one stayed in the Tab order (the tab
        # widget hands its focus to it), so Tab from the list went nowhere
        self.tabs.tabBar().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tabs.setFocusProxy(None)   # pyright: ignore[reportArgumentType]  # None clears it
        self._page_keys = [p[0] for p in pages]
        self._adv_row = self._page_keys.index(self.ADVANCED)
        adv = self.categories.item(self._adv_row)
        adv.setFlags(Qt.ItemFlag.ItemIsEnabled)   # a switch, never the page you're on
        self.categories.setItemDelegate(_Row(self.categories))
        self._adv_delegate = _AdvancedRow(self.categories)
        self.categories.setItemDelegateForRow(self._adv_row, self._adv_delegate)
        self.categories.currentRowChanged.connect(self._row_picked)
        self.categories.itemClicked.connect(self._row_clicked)
        self.categories.itemActivated.connect(self._row_clicked)   # (Enter)
        # a mouse press on the Show advanced row would make it the current row until the
        # release, so the page's own row lost its highlight and got it back on every
        # click: the press does the switch here instead, and the list never sees it
        self.categories.viewport().installEventFilter(self)
        self._adv_clicked = QElapsedTimer()
        self.tabs.currentChanged.connect(self._build_page)
        self.tabs.currentChanged.connect(self._page_shown)
        for i in range(self.tabs.count()):
            self._tab_area(i).verticalScrollBar().rangeChanged.connect(self.sections.sync)
        self._advanced = bool(getattr(mw.cfg, "settings_advanced", False))
        yield
        self._fold()
        self.show_page(page)
        self.privacy._offline_sync()
        yield
        # a search box over the categories: 13 pages are a lot to look through for one
        # switch. Typing hides every card without the word and every page without a card.
        self.search_box = QLineEdit()
        # (a page: "Settings" is the heading right over it)
        self.search_box.setPlaceholderText(_("Search"))
        icons.clear_button(self.search_box)
        self.search_box.setAccessibleName(_("Search settings"))
        self.search_box.setFixedWidth(196)
        # no right-click menu over a few words: Ctrl+C / Ctrl+V still copy and paste
        self.search_box.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self._search_wait = QTimer(self, singleShot=True, interval=150)
        self._search_wait.timeout.connect(self._start_search)
        self._search_step = QTimer(self, singleShot=True, interval=0)
        self._search_step.timeout.connect(self._step_search)
        self.search_box.textChanged.connect(lambda _t: self._search_wait.start())
        find = QShortcut(QKeySequence.StandardKey.Find, self)
        find.activated.connect(lambda: (
            self.search_box.setFocus(Qt.FocusReason.ShortcutFocusReason),
            self.search_box.selectAll()))
        side = self._side = QVBoxLayout()
        side.setContentsMargins(0, self.PAGE_TOP, 0, 0)   # (raised by _level_with_rail)
        side.setSpacing(8)
        # a page, not a window: back to the tab you were on (as Escape or a rail
        # tab does), on its own row over the search with the page's name, so the
        # search box still lines up with the categories; narrow, over the icons
        back = self.back_btn = _BackArrow()
        back.setProperty("quiet", True)
        icons.set_icon(back, "back")
        back.setAccessibleName(_("Back"))
        back.setAutoDefault(False)
        back.clicked.connect(self.accept)
        mouseback.mark(back)
        # the page's name in the rail's "Onion Board" size, with a cog after it in the
        # theme's colour (decoration, not a button)
        self.page_title = QLabel(_("Settings"))
        self.page_title.setObjectName("pagetitle")
        self.title_cog = _Mark("settings", "accent", self.TITLE_COG)
        self.title_cog.setObjectName("pagetitlecog")   # (moved by _level_icons)
        self._title_cog()
        # Keep the arrow compact and centred, with room between its hover
        # background and the heading.
        back.setFixedSize(self.BACK_SIZE, self.BACK_SIZE)
        back.setStyleSheet(self.BACK_STYLE)
        top = self._top = QHBoxLayout()
        top.setSpacing(2)   # (the heading close after the arrow)
        top.addWidget(back, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.page_title)
        top.addSpacing(4)   # (the cog as close as the arrow)
        top.addWidget(self.title_cog)
        top.addStretch(1)
        side.addLayout(top)
        side.addWidget(self.search_box)
        side.addWidget(self.categories, 1)
        yield
        right = self._right = QVBoxLayout()
        right.setContentsMargins(0, self.PAGE_TOP, 0, 0)
        right.setSpacing(8)
        self._heading_row = QHBoxLayout()   # (narrow: with the search box in it)
        self.category_title.setMinimumHeight(self.BACK_SIZE)
        self._heading_row.addWidget(self.category_title)
        self._heading_row.addWidget(self.sections, 0, Qt.AlignmentFlag.AlignTrailing)
        right.addLayout(self._heading_row)
        right.addWidget(self.tabs, 1)
        content = self._content = QHBoxLayout()
        content.setSpacing(16)
        content.addLayout(side)
        content.addLayout(right, 1)
        # a search that finds nothing says so, in place of the pages
        self.no_match = QLabel()
        self.no_match.setObjectName("hint")
        self.no_match.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.no_match.setWordWrap(True)
        self.no_match.hide()
        right.addWidget(self.no_match, 1)
        # as wide as the other tabs get, so a wide window doesn't pull the list and the
        # controls apart
        body = QWidget()
        content.setContentsMargins(0, 0, 0, 0)
        yield
        body.setLayout(content)
        yield
        lay.addWidget(capped(body))
        QWidget.setTabOrder(back, self.sections)
        self._narrow = False
        self._made = True
        if self._resized:
            self.heading._fit_width(self.width())

    BAR_SLACK = 8   # px the list may run over before its scroll bar shows

    def _categories_bar(self, _lo: int, hi: int):
        self.categories.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff if hi <= self.BAR_SLACK
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    # ------------------------------------------------------------------ advanced
    def _row_picked(self, row: int):
        """A row became the current one: its page (the Show advanced row has none)."""
        if row >= 0 and row != self._adv_row:
            self.tabs.setCurrentIndex(row)

    def _row_clicked(self, item):
        """The Show advanced row clicked (or Enter on it). A double click's second
        click (and its activation) is the same click, not a second switch."""
        if self.categories.row(item) != self._adv_row:
            return
        clicked = self._adv_clicked
        if clicked.isValid() and clicked.elapsed() < QApplication.doubleClickInterval():
            self.categories.setCurrentRow(self.tabs.currentIndex())
            return
        self._adv_clicked.start()
        self._set_advanced(not self._advanced)

    def eventFilter(self, obj, e):
        cats = getattr(self, "categories", None)
        if (cats is not None and obj is cats.viewport()
                and e.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                                 QEvent.Type.MouseButtonRelease)
                and cats.indexAt(e.position().toPoint()).row() == self._adv_row):
            # (a double click's second press comes as a DblClick: the same click)
            if e.type() == QEvent.Type.MouseButtonPress and e.button() == Qt.MouseButton.LeftButton:
                self._set_advanced(not self._advanced)
            return True
        return super().eventFilter(obj, e)

    def _page_shown(self, i: int):
        """The list follows the page; an advanced page opened from elsewhere (a link,
        Offline mode's Privacy page) opens the advanced rows too."""
        if i > self._adv_row and not self._advanced:
            self._set_advanced(True)
        if 0 <= i < len(self._page_keys) and self._page_keys[i] == "storage":
            self.storage.refresh()   # sounds were added or removed since it was last shown
        if self.counting and not self._search_moves and 0 <= i < len(self._page_keys):
            usage.used(f"settings-page-{self._page_keys[i]}")   # the page's name only
        self.categories.setCurrentRow(i)
        if i >= 0:
            self.category_title.setText(self.categories.item(i).data(Qt.ItemDataRole.UserRole + 1))
            self.sections.sync()

    def _advanced_only(self, w: QWidget, show_when_basic: bool = False,
                       also: Callable[[], bool] | None = None) -> QWidget:
        """A card (or `show_when_basic`: its "more" button) on a basic page that only
        shows with Show advanced on: the expert ones (buffering, speech servers…) read as
        things a new user had to understand. `also`: another rule it must pass too
        (the voices card: only with the Voice tab)."""
        if not hasattr(self, "_adv_widgets"):
            self._adv_widgets: list[tuple[QWidget, bool]] = []
        self._adv_widgets.append((w, show_when_basic))
        w.setProperty("adv_card", not show_when_basic)
        w._adv_also = also   # pyright: ignore[reportAttributeAccessIssue]
        if not self._adv_shows(w, show_when_basic):
            w.hide()   # (never show() it here: not in its page yet, it'd flash up as a
        return w       # little window of its own)

    def _adv_shows(self, w: QWidget, basic: bool = False) -> bool:
        on = getattr(self, "_advanced", bool(getattr(self.mw.cfg, "settings_advanced", False)))
        also = getattr(w, "_adv_also", None)
        return on != basic and (also is None or also())

    def _sync_advanced_cards(self):
        for w, basic in getattr(self, "_adv_widgets", ()):
            if qt_valid(w):
                w.setVisible(self._adv_shows(w, basic))
                w.setProperty("search_hid", False)

    def _set_advanced(self, on: bool):
        self._advanced = on
        self._sync_advanced_cards()
        if on:
            usage.used("settings-advanced")
        if getattr(self.mw.cfg, "settings_advanced", None) != on:
            self.mw.set_option("settings_advanced", on)
        if not on and self.tabs.currentIndex() > self._adv_row:
            self.tabs.setCurrentIndex(0)   # (its row is about to go)
        self._fold()
        self.categories.setCurrentRow(self.tabs.currentIndex())

    def _fold(self, searching: bool | None = None):
        """The advanced rows hidden or shown, and the switch's words to match. A search
        shows every page it finds, and hides the switch. `searching`: whether words
        are being searched for (None: whether the box has any)."""
        item = self.categories.item(self._adv_row)
        title = _("Hide advanced") if self._advanced else _("Show advanced")
        self._adv_delegate.open = self._advanced
        item.setData(Qt.ItemDataRole.UserRole + 1, title)
        narrow = getattr(self, "_narrow", False)
        item.setText("" if narrow else title)
        item.setToolTip(title if narrow else "")
        if searching is None:
            box = getattr(self, "search_box", None)
            searching = box is not None and bool(box.text().split())
        item.setHidden(searching)
        if searching:
            return
        offline = self._offline_pages()
        for i in range(self._adv_row + 1, self.categories.count()):
            self.categories.item(i).setHidden(
                not self._advanced or self._page_keys[i] in offline)
        self.categories.scheduleDelayedItemsLayout()   # (the switch's row may be taller now)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if not self._made:
            self._resized = True
            return
        self.heading._fit_width(self.width())
        QTimer.singleShot(0, self.heading._level_with_rail)   # once the rows have their places

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self.heading._level_with_rail)

    def show_page(self, page: str):
        """Go to `page` (also when the window is open already and asked for another).
        Hidden in Offline mode: the Privacy page with its switch instead; an unknown
        page: the first one. A search in the box is cleared first, or it hid the page."""
        box = getattr(self, "search_box", None)
        if box is not None and box.text():
            box.clear()
            self._apply_search("")
        keys = self._page_keys
        if page in self._offline_pages():
            page = "privacy"
        i = keys.index(page) if page in keys and page != self.ADVANCED else 0
        if self.tabs.currentIndex() != i:
            self.tabs.setCurrentIndex(i)   # (currentChanged runs _page_shown)
        else:
            self._page_shown(i)   # the same page again: no signal, still opened
        self._build_page(self.tabs.currentIndex())

    # ------------------------------------------------------------------ search
    @staticmethod
    def _words_of(card: QWidget) -> str:
        """Every word a card shows, lower-cased: its labels, buttons, boxes and
        dropdown items (tags stripped: some labels are rich text)."""
        bits = [card.property("search_words") or ""]
        for w in card.findChildren(QWidget):
            if w.property("no_search"):   # a folder path: its letters aren't a setting
                continue
            # a painted name (ThemeCard): only text, not a widget kept as `name`
            if isinstance(name := getattr(w, "name", None), str) and name:
                bits.append(name)
            if isinstance(w, ThemeCard):
                bits.extend(("themes colors colours", _("Theme style"), _("Highlight colour")))
            if isinstance(w, (QLabel, QAbstractButton)):
                bits.append(w.text())
            elif isinstance(w, QComboBox):
                bits += [w.itemText(i) for i in range(w.count())]
            elif isinstance(w, QLineEdit):
                bits.append(w.placeholderText())
        return html.unescape(re.sub(r"<[^>]+>", " ", " ".join(bits))).lower()

    SEARCH_SLICE_S = 0.05   # build lazy/stale pages in ~50 ms slices so search never freezes

    def _start_search(self):
        """Run a search after typing pauses: build any unbuilt or stale pages in short
        slices so the window stays responsive instead of building all 13 pages at once."""
        self._search_step.stop()
        text = self.search_box.text()
        if not text.strip():
            self._apply_search(text)
            return
        if self._unbuilt or self._stale:
            self._step_search()
        else:
            self._apply_search(text)

    def _step_search(self):
        text = self.search_box.text()
        if not text.strip():
            self._apply_search(text)
            return
        todo = [*self._unbuilt, *sorted(self._stale)]
        if not todo:
            self._apply_search(text)
            return
        self._searching = True
        try:
            deadline = time.monotonic() + self.SEARCH_SLICE_S
            for i in todo:
                self._build_page(i)
                if time.monotonic() >= deadline:
                    break
        finally:
            self._searching = False
        if self._unbuilt or self._stale:
            self._search_step.start()
        else:
            self._apply_search(text)

    def _apply_search(self, text: str):
        """Hide every card without the words, and every page without a card left;
        land on the first page that has one. Empty: everything back."""
        words = text.lower().split()
        self.padwatch.search(words)
        if words:
            self._searching = True
            try:
                # a page not built yet can't be searched (nor a stale one trusted: and
                # built afresh when shown, it would lose what the search hid)
                for i in [*self._unbuilt, *sorted(self._stale)]:
                    self._build_page(i)
            finally:
                self._searching = False
        audio_tabs = getattr(self, "audio_tabs", None)
        if audio_tabs is not None:   # (whichever Audio tab a card is on, it can be found)
            audio_tabs.search(bool(words))
        first = named = None
        # whole words (at a word's start): the page that says them most, unless the one
        # you're on says them too, nearly as often ("tor" is inside "history" and
        # "monitor" on General: it goes to Connection, not the first page with the
        # letters; "theme", once in Lite mode's words on General, goes to Appearance)
        starts = [re.compile(r"\b" + re.escape(w)) for w in words]
        best, best_n, cur_n = None, 0, 0
        for i in range(self.tabs.count()):
            if i == self._adv_row:
                continue   # (_fold)
            title = self.categories.item(i).data(Qt.ItemDataRole.UserRole + 1).lower()
            if self._page_keys[i] in self._offline_pages():   # hidden in Offline mode
                self.categories.item(i).setHidden(True)
                continue
            if i in self._unbuilt or i in self._building:   # (unbuilt, or mid-build)
                self.categories.item(i).setHidden(False)
                continue
            page = self._tab_page(i)
            if page is None:
                self.categories.item(i).setHidden(False)
                continue
            open_folds(page, bool(words))
            hits = whole = 0
            for card in page.findChildren(QFrame, "setcard"):
                # (_offline_hide; the Mic effect card off the mic route) as if it weren't there
                if card.property("offline_hid") or card.property("route_hid"):
                    continue
                said = self._words_of(card) if words else ""
                match = all(w in title or w in said for w in words)
                if card.property("adv_card") and not self._advanced:
                    # an advanced card on a basic page: only a search brings it out
                    also = getattr(card, "_adv_also", None)
                    match = match and (also is None or also())
                    card.setVisible(bool(words) and match)
                    hits += bool(words) and match
                    if match and words:
                        whole += min(len(r.findall(f"{title} {said}")) for r in starts)
                    continue
                if not match and not card.isHidden():
                    card.hide()
                    card.setProperty("search_hid", True)
                elif match and card.property("search_hid"):
                    card.show()
                    card.setProperty("search_hid", False)
                if match and words and card is getattr(self, "look_box", None):
                    self._look_pick(words)   # (the look box: show the tab with the words)
                hits += match
                if match and words:
                    whole += min(len(r.findall(f"{title} {said}")) for r in starts)
            self.categories.item(i).setHidden(bool(words) and not hits)
            if whole > best_n:
                best, best_n = i, whole
            if i == self.tabs.currentIndex():
                cur_n = whole
            if hits and first is None:
                first = i
            # "hotkey" goes to the Hotkeys page, not the first page that mentions one (at
            # a word's start: "tor" is in "Storage", and goes to Connection's Tor)
            if hits and named is None and words and all(
                    re.search((r"\b" if w[:1].isalnum() else "") + re.escape(w), title)
                    for w in words):
                named = i
        if audio_tabs is not None:
            audio_tabs.searched(bool(words))
        nothing = bool(words) and first is None
        # the names only, never what was typed (usage.py): once a search, not once each
        # time typing stops for a moment, and again only once the box is emptied
        usage.shown("settings-search", bool(words) and not nothing)
        usage.shown("settings-search-nothing", nothing)
        self.no_match.setText(_("No settings match “{text}”", text=text.strip()))
        self.no_match.setVisible(nothing)
        self.tabs.setVisible(not nothing)
        self.category_title.setVisible(not nothing)
        self.sections.sync()
        self._fold(bool(words))
        on_hidden = self.categories.item(self.tabs.currentIndex()).isHidden()
        self._search_moves = True   # the search moved it, not a click: not a page opened
        try:
            if named is not None:
                self.tabs.setCurrentIndex(named)
            elif best is not None and cur_n * BUSIER <= best_n:
                self.tabs.setCurrentIndex(best)
            elif words and first is not None and on_hidden:
                self.tabs.setCurrentIndex(first)
        finally:
            self._search_moves = False

    def _category_icons(self):
        for i in range(self.categories.count()):
            item = self.categories.item(i)
            name = item.data(Qt.ItemDataRole.UserRole)
            item.setIcon(icons.icon(name, "muted", selected="text_hi"))   # (as the rail's)
        if getattr(self, "title_cog", None) is not None:
            self._title_cog()
            QTimer.singleShot(0, self.heading._level_with_rail)   # (a new theme: maybe a new font)

    def _title_cog(self):
        """The heading's cog in this theme's accent (redrawn when the theme changes)."""
        self.title_cog.update()

    # ------------------------------------------------------------------ pages
    @staticmethod
    def _scroll() -> QScrollArea:
        """Pages scroll: a tall one (Hotkeys) otherwise gets squashed, rows on top of
        each other, whenever the window can't grow to fit it (maximized, small screen)."""
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QScrollArea.Shape.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sa.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # Tab goes straight to the page's first control
        return sa

    @staticmethod
    def _fill(sa: QScrollArea, page: QWidget):
        for label in page.findChildren(QLabel):
            # (a short field label beside its control keeps one line: wrapping, the
            # row squeezed it onto two with room to spare)
            wrap = not label.property("keepline")
            if label.wordWrap() != wrap:
                label.setWordWrap(wrap)
        for combo in page.findChildren(QComboBox):
            if not combo.property("fitwords"):   # (one that's as wide as its longest choice)
                combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(6)
        sa.setWidget(page)

    def _build_page(self, i: int):
        """Build a lazy page or refresh a stale one (mark_stale)."""
        if i in self._building:
            return
        if i in self._stale:
            if self._page_keys[i] == "achievements":
                # Keep the tiles and filters. A search also needs newly revealed
                # names, even if the user hasn't returned to the page yet.
                self.achievements.refresh()
                self._stale.discard(i)
            else:
                self._rebuild_page(i)
        elif i in self._unbuilt:
            self._building.add(i)
            try:
                self._fill(self._tab_area(i), self._make(i))
                self._unbuilt.pop(i, None)
            finally:
                self._building.discard(i)

    def _make(self, i: int) -> QWidget:
        """Page i built, noting the attributes it keeps on the dialog (its widgets, its
        callbacks) for _rebuild_page."""
        before = set(vars(self))
        page = self._builders[i]()
        self._page_attrs[i] = set(vars(self)) - before
        return page

    def mark_stale(self, keys) -> None:
        """Those pages (the ones built) are refreshed the next time they're shown or
        searched: they show state from outside the config (downloads, add-ons, updates).
        A closed Settings that showed one is kept, not built again from scratch (a
        few hundred ms on a slower PC, and every page loaded again behind it)."""
        self._stale |= {i for i, k in enumerate(self._page_keys)
                        if k in keys and i in self._builders and i not in self._unbuilt}

    def _rebuild_page(self, i: int):
        """A stale page built afresh, in one go: what the old one kept on the dialog
        goes first (lists and dicts several pages fill stay), the new one is filled in,
        then the old one is freed. Until now the old one was alive, hidden, so anything
        still holding it (a download's answer) found it as it was; after, its widgets
        are gone, as when a whole Settings was freed (and out of those lists)."""
        self._stale.discard(i)
        old_attrs = self._page_attrs.pop(i, set())
        kept = {}   # put back if the new page can't be built (the old one stays)
        for name in old_attrs:
            if name in vars(self) and not isinstance(vars(self)[name], (dict, list)):
                kept[name] = vars(self).pop(name)
        before = set(vars(self))
        sa = self._tab_area(i)
        self._building.add(i)
        old = sa.takeWidget()
        try:
            self._fill(sa, self._make(i))
        except Exception:
            if old is not None and sa.widget() is None:
                sa.setWidget(old)
            for name in set(vars(self)) - before:   # the half-built page's
                vars(self).pop(name, None)
            vars(self).update(kept)
            self._page_attrs[i] = old_attrs
            self._stale.add(i)
            raise
        finally:
            self._building.discard(i)
        if old is not None:
            from soundboard.features.setup.cardhome import give_back
            give_back(old)   # (Setup's Your mic card, if it's visiting this page)
            shiboken6.delete(old)

        def gone(x) -> bool:
            if isinstance(x, tuple):
                return any(gone(y) for y in x)
            return isinstance(x, QObject) and not qt_valid(x)
        for v in list(vars(self).values()):
            if isinstance(v, dict):
                for k in [k for k, w in v.items() if gone(k) or gone(w)]:
                    del v[k]
            elif isinstance(v, list):
                v[:] = [x for x in v if not gone(x)]

    def _tab_area(self, i: int) -> QScrollArea:
        """Page i's scroll area (each tab is one)."""
        sa = self.tabs.widget(i)
        assert isinstance(sa, QScrollArea)
        return sa

    def _tab_page(self, i: int) -> QWidget | None:
        """Page i's contents, or None when a lazy or mid-build page has no widget yet."""
        return self._tab_area(i).widget()

    @staticmethod
    def _card(title: str, hint: str = "", icon: str = "", beside=(), end=(), details=False):
        """A Settings card: `icon` in front of the title (panel.heading_row, centred on
        its cap height), `beside` right after the title (a Re-scan), `end` at the far end
        of it (a status pill), the hint under it, or with `details` folded away behind an
        ⓘ after the title (for how it works, never for a warning)."""
        card = QFrame()
        card.setObjectName("setcard")
        theme.vary_texture(card)
        v = QVBoxLayout(card)
        v.setContentsMargins(*SettingsDialog.CARD_MARGINS)
        v.setSpacing(8)
        h = None
        if hint:
            h = QLabel(hint)
            h.setObjectName("hint")
            h.setWordWrap(True)
            if details:
                beside = (*beside, info_fold(h))
        if icon:
            from soundboard.ui.kit.panels.panel import heading_row
            row, t, _marks = heading_row(title, icon, beside=beside, end=end,
                                          room=SettingsDialog.HEAD_ROOM)
            # the title takes the room the row has, so it only wraps when it doesn't
            # fit (sharing it with the row's stretch, it wrapped at half the width).
            # With something right after it, it's never wider than its words: that would
            # push the other to the far end
            for i in range(2, row.count()):
                row.setStretch(i, 0)
            row.setStretch(1, 1)
            if beside:
                t.setProperty("snug", True)
            # one widget, so a page can hide the whole heading (the look box's tabs)
            head = QWidget()
            head.setLayout(row)
            v.addWidget(head)
        else:
            t = QLabel(title)
            t.setObjectName("section")
            v.addWidget(t)
        if h is not None:
            v.addWidget(h)
        return card, v

    def _page(self):
        w = SettingsPage()
        v = QVBoxLayout(w)
        # no top margin: the first card starts level with the search box
        v.setContentsMargins(sided(w, 0, 0, 16, 12))
        v.setSpacing(12)
        return w, v

    # Settings > Tabs: what each tab that can be switched off is for (taboff.KEYS)
    TAB_HINTS = {
        "upnext": _("See what's playing and what plays next, in order."),
        "autoplay": _("Play sounds on a schedule or after an event."),
        "radio": _("Internet radio stations from around the world."),
        "apps": _("Send another program's sound (a music player, a game) to others."),
        "triggers": _("Play a sound when something shows up on your screen (Onion Watch)."),
        "voice": _("The voice changer, AI voices and talking as a computer voice. Off: "
                   "your mic goes out as it is."),
        "store": _("Sounds and voices other players shared, voted on: add them, or share "
                   "your own."),
        "pocket": _("Tap your pads on your phone to play them here (Onion Pocket)."),
    }

    def _tabs(self):
        w, v = self._page()
        card, cv = self._card(
            _("Tabs"),
            _("Switch off the tabs you don't use. A switched-off tab is gone from the window and "
              "doesn't load at all, so nothing of it runs in the background. Switch it back on "
              "any time, here or with + More tabs after the tabs. Right-click a tab to hide it."),
            icon="sounds", details=True)
        from soundboard.ui.rail.tabinfo import TAB_INDEX, TABS, rail_order
        self.tab_boxes: dict[str, QCheckBox] = {}
        for key in rail_order(self.mw.cfg.sidebar_order):   # as the tabs beside it
            text = TABS[TAB_INDEX[key]][0]
            if key in self.TAB_HINTS:
                self.tab_boxes[key] = self._option(
                    cv, text, self.TAB_HINTS[key], self.mw.tabctl.tab_on(key),
                    lambda on, k=key: self.mw.tabctl.set_tab_on(k, on))
            else:   # Sounds and Setup: the board itself, and where it sends
                box = self._option(cv, text, _("Always on."), True, lambda _on: None)
                box.setEnabled(False)
        self.tabs_offline_note = QLabel(_("Offline mode is on, so the tabs that need the "
                                          "internet are hidden and greyed out here. Switch it "
                                          "off in Privacy & security to use them."))
        self.tabs_offline_note.setObjectName("hint")
        self.tabs_offline_note.setWordWrap(True)
        cv.addWidget(self.tabs_offline_note)
        v.addWidget(card)
        self.privacy._offline_sync()
        v.addStretch(1)
        return w

    def _tab_switched(self, key: str, on: bool):
        """A tab was switched off or on (here, or by importing settings): its box, and
        the other pages' parts that belong to it (built already, they'd still point at
        the tab that was there)."""
        box = getattr(self, "tab_boxes", {}).get(key)
        if box is not None and box.isChecked() != on:
            with QSignalBlocker(box):
                box.setChecked(on)
        if key == "triggers" and hasattr(self, "_watch_refresh"):
            self._watch_refresh()
        if key == "voice" and hasattr(self, "voices_card"):
            self.voices_card.setVisible(on and (self._advanced or not self.voices_card.property(
                "adv_card")))   # (gone, the Voices tab goes)

    def _link_button(self, text: str, url: str, icon: str = "",
                     primary: bool = False) -> QPushButton:
        btn = WrapButton(text)   # a long translation wraps rather than widen the page
        if primary:   # the filled main button: its icon in its words' colour
            btn.setObjectName("primary")
        if icon:
            icons.set_icon(btn, icon, "on_accent" if primary else None)
        btn.clicked.connect(lambda: busy.open_url(
            url, btn, opened=_("✓ Opened in your browser"),
            failed=_("Couldn't open your browser. The page is")))
        return btn

    def _note_card(self):
        card, cv = self._card(_("A note from me"), icon="edit")
        self.alien_note = onionalien.AlienNote(NOTE)
        cv.addWidget(self.alien_note)
        return card

    # ------------------------------------------------------------------ add-ons
    ADDONS_W = 760   # the Add-ons page's cards stop growing here (a wide window
    #                  stretched them into long thin bars with the buttons far apart)

    class _AddonRelay(QObject):
        """A check for a newer add-on, back on the UI thread: (offer, error text)."""
        done = Signal(object, str)

    # the button columns, in order; "get" stands in for "check" while it isn't in
    ADDON_COLUMNS = (("check", "get"), ("report",), ("reinstall",), ("remove",))


    _data_syncing = False

    def _option(self, cv, text: str, hint: str, on: bool, changed, extra=None):
        """A checkbox with a short label and its explanation underneath (a long
        translation goes onto two lines). `extra` (an icon button) sits right after the
        box's text."""
        box = WrapCheck(text)
        box.setChecked(on)
        box.toggled.connect(changed)
        if extra is None:
            cv.addWidget(box)
        else:
            row = QHBoxLayout()
            row.setSpacing(4)
            row.addWidget(box)
            row.addWidget(extra)
            row.addStretch(1)
            cv.addLayout(row)
        h = QLabel(hint)
        h.setObjectName("hint")
        h.setWordWrap(True)
        h.setContentsMargins(sided(h, 26, 0, 0, 4))   # under the box's text, not its tick
        cv.addWidget(h)
        return box

    # what each switch contacts, and when (soundboard.online.network.net.FEATURES)
    NET_HINTS = {
        "sounds_web": _("Searches and pasted links on the Sounds tab go to that site, and "
                        "search results show its thumbnails. Off: the search bar only "
                        "searches your own sounds."),
        "sound_packs": _("Free sound packs (Sounds tab → Library) reads the list of packs "
                         "from GitHub, and downloads one from there when you press Add."),
        "sound_store": _("The Community tab: the project's own store, for its list, the "
                         "sounds and voices you play or add, your votes and what you share."),
        "ytdlp_update": _("Keeps downloading from YouTube and other sites working: checks "
                          "GitHub for a version of yt-dlp the app's makers approved and "
                          "gets it from PyPI when you update it (Updates > Helper "
                          "programs), or by itself if you ticked Update automatically."),
        "radio": _("The station directory (Radio Browser) and the stations you play. Off: "
                   "the Radio tab contacts nobody."),
        "app_update": _("Asks GitHub for the latest release, and downloads its installer "
                        "when you press Update now."),
        "addons": _("Downloads Onion Watch (Triggers tab), its updates, and what an "
                    "add-on needs when you install it (from GitHub and PyPI)."),
        "voices": _("Downloads the extra voices and languages you pick on the Voice tab "
                    "(from Hugging Face and Windows Update). Off: what's already here still "
                    "works."),
        "voice_servers": _("Voices you added that run on another computer over the "
                           "internet. Ones running on this PC always work."),
        "setup_downloads": _("The setup guide's Install button downloads VB-Cable (the "
                             "virtual cable) from vb-audio.com. Not needed if your sounds go "
                             "straight into your mic, to another device or nowhere. Off: "
                             "install it yourself from there."),
        "tor_download": _("Get Tor / Update Tor (Connection page) downloads Tor from the "
                          "Tor Project (dist.torproject.org). Off: a Tor that's already "
                          "here still works."),
        "ffmpeg_download": _("Get FFmpeg (Updates) installs FFmpeg, the free tool "
                             "that plays M4A, AAC and video files (through Microsoft's "
                             "winget). Off: install it yourself from ffmpeg.org."),
        "usage_stats": _("Anonymous usage stats once a day, and a log with your mic's name "
                         "if your mic's set-up fails."),
        "twitch": _("Only once you click Connect Twitch (Settings > Remote): channel points, "
                    "alerts and chat commands from your channel. Off: never contacts Twitch."),
    }

    # ---- Offline mode: what only works online is hidden, not left greyed out
    OFFLINE_PAGES = ("data", "updates")   # whole pages about downloads and updates

    @classmethod
    def _offline_pages(cls) -> tuple[str, ...]:
        from soundboard.online.network import net
        return cls.OFFLINE_PAGES if net.offline() else ()

    def done(self, r):
        # unhooking a slot that was never hooked (Updates card not built, or done()
        # twice) only prints PySide's "Failed to disconnect" RuntimeWarning
        if getattr(self, "_upd_wired", False):
            self._upd_wired = False
            for sig, slot in ((self.mw.update_done, self.connection._updates_done),
                              (self.mw.update_state, self.connection._updates_state)):
                try:
                    sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        self._search_wait.stop()   # closed mid-search: no pages built behind it
        self._search_step.stop()
        # hiding it hands the focus on as if Tab were pressed (a keyboard ring on the
        # Sounds rail tab): the window takes it back, but only knows to if told here
        fw = QApplication.focusWidget()
        self.had_focus = fw is not None and self.isAncestorOf(fw)
        super().done(r)




