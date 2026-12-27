"""WindowParts, the base of MainWindow's mixins (windowtoasts, windowtabs, windowlife,
windowoptions, hearcheck): the window's parts that WindowBuilder makes, and for the type
checker only, what MainWindow itself provides. At run time it's a plain, empty class
(MainWindow itself is the QMainWindow)."""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import QMainWindow

if TYPE_CHECKING:
    from pathlib import Path

    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QPushButton
    from soundboard.ui.kit.widgets import Meter
    from soundboard.features.radio.radiopanel import RadioOff, RadioTab
    from soundboard.ui.window.taboff import TabLoading
    from soundboard.ui.rail import sidebar
    from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout,
                                   QLabel, QLineEdit, QProgressBar, QSlider, QStackedWidget,
                                   QVBoxLayout, QWidget)
    from soundboard.ui.window.tabs import moretabs
    from soundboard.features.apps.appspanel import ElidedLabel
    from soundboard.features.setup.devices.destpanel import DestPanel, ModeButton
    from soundboard.features.downloads.downloadbar import DownloadBar
    from soundboard.ui.window.dropveil import DropVeil
    from soundboard.ui.player.playerbuild import CutPill
    from soundboard.features.sounds.linkbar import LinkBar
    from soundboard.ui.bun.brand.logowidget import LogoWidget
    from soundboard.features.sounds.library.padbatch import PadSelection
    from soundboard.ui.kit.panels.panel import EqPanel, Flow, ViewToggle, VolumeControl
    from soundboard.ui.kit.controls.volpresets import VolumePresetsButton
    from soundboard.ui.kit.dialogs.failreport import FailReport
    from soundboard.ui.kit.controls.playbutton import PlayButton
    from soundboard.ui.kit.topbar import TopBar
    from soundboard.features.setup.setupshow import SetupShow
    from soundboard.ui.rail.sidebar import SideTabs
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    from soundboard.ui.kit.widgets import (DropdownMenu, EdgeMatch, EndMenu, NameAndSeek,
                                           PadGrid, SeekSlider, WindowRoot)
    from soundboard.features.sounds.youtube.ytsearch import SearchResults

# WindowParts is a plain, empty class at run time
_Window = QMainWindow if TYPE_CHECKING else object


class WindowParts(_Window):
    # ---- the window's parts: made once by WindowBuilder (ui/window/windowbuild.py), used by
    # the window and its controllers
    about_menu: DropdownMenu
    _act_export_cat: Any
    _add_menu: DropdownMenu
    _keys_menu: EndMenu
    _overlay_menu: EndMenu
    _add_link: QAction
    _packs_act: QAction
    also_rows: Any
    also_views: Any
    apps: Any
    _attach_release: Any
    _attaching: bool
    _body: QWidget
    _body_lay: Any
    _bars_lay: QVBoxLayout   # the notices over the page
    btn_about: QPushButton
    btn_add: QPushButton
    btn_air: QPushButton
    route_switch: QWidget   # Driver | Virtual cable | Nobody, in the mic card
    route_pick: QWidget     # Send to: which cable, when there's more than one
    seg_off: QPushButton
    seg_device: QPushButton
    seg_cable: QPushButton
    seg_mic: QPushButton
    btn_bin: QPushButton
    btn_cablefix: QPushButton
    btn_cablemic: QPushButton
    _cable_started: bool   # Install the free virtual cable was clicked (check again shows)
    install_glow: Any      # glow.py Glow on btn_install (the mic route's main button)
    discord_card: Any
    btn_check: QPushButton
    btn_folder: QPushButton
    btn_game: QPushButton
    btn_guide: Any
    btn_install: QPushButton
    btn_keys: QPushButton
    btn_overlay: QPushButton
    btn_meeting: QPushButton
    btn_michange: QPushButton
    btn_micoff: QPushButton
    btn_micredo: QPushButton
    btn_mictest: QPushButton
    btn_mictips: Any
    btn_mic_rescan: Any
    btn_cableinfo: Any
    btn_micupdate: QPushButton
    btn_more: QPushButton
    btn_resources: QPushButton
    btn_release_ram: QPushButton
    place_resources: Callable[[], None]   # those two, in the toolbar's spare room
    btn_more_tabs: QPushButton
    btn_nomic: QPushButton
    btn_pp: PlayButton
    btn_rescan: QPushButton
    btn_restart_pc: QPushButton
    btn_mic_cable: QPushButton
    btn_rmcable_on: QPushButton
    btn_size: QPushButton
    btn_skip: QPushButton
    btn_st: QPushButton
    btn_update: sidebar.UpdateCard
    btn_video: QPushButton
    btn_view: QPushButton
    pad_view_toggle: ViewToggle
    btn_yt: QPushButton
    _cable_gone: bool
    card_meter: Meter
    cat_bar: Any
    cb_main: Any
    cb_mic: Any
    cb_mon: Any
    cb_route: QComboBox
    _chip_ids: tuple
    _chips: dict[str, QWidget]
    _chips_hl: Flow
    chk_level: QCheckBox
    chk_mic: QCheckBox
    chk_monitor: QCheckBox
    _content: QStackedWidget
    _deck_rows: list[QHBoxLayout]
    _deck_tabs: list[QPushButton]
    _deck_titles: list[QWidget]
    _decks: list[tuple[QWidget, ...]]
    dest_panel: DestPanel
    dev_card: Any
    _done_toast: str | None
    download_bar: DownloadBar
    drop_veil: DropVeil
    eq: EqPanel
    eq_card: Any
    ff_bar: TopBar
    addon_bar: TopBar
    _fit_tab: Any
    _full: WindowRoot
    _full_row: QHBoxLayout
    gear: QPushButton
    grid: PadGrid
    helpcard: Any
    how_title: Any
    how_home: Any
    hp_lbl: Any
    _install_icon: tuple | None
    _link_wait: QTimer
    linkbar: LinkBar
    logo: LogoWidget
    _mic_icon: tuple[str, str] | None
    _mic_tone: str | None
    mic_lbl: Any
    mic_icon: Any
    mic_line: QLabel
    mic_meter: Any
    mic_pill: QLabel
    mic_reason: QLabel
    mic_report: FailReport
    mic_log_note: QLabel
    mic_state_icon: QLabel
    mic_status: QFrame
    mic_fix: QWidget
    mic_icon_col: QVBoxLayout
    mic_sub: QLabel
    mic_update_icon: Any
    mic_update_note: QFrame
    mic_update_text: QLabel
    mic_ways: Flow
    mini_air: QPushButton
    mini_bun: QPushButton
    mini_full: QPushButton
    _mini_card: QFrame
    _mini_card_lay: QVBoxLayout
    _mini_connection: QHBoxLayout
    _mini_one_row: bool
    _mini_top: QHBoxLayout
    mini_connection: CutPill
    mini_download_bar: DownloadBar
    mini_mic: QPushButton
    mini_name: ElidedLabel
    mini_pp: PlayButton
    mini_seek: SeekSlider
    mini_skip: QPushButton
    mini_st: QPushButton
    mini_stop: QPushButton
    mini_time: QLabel
    _mini_v: QVBoxLayout
    mixer: Any
    _mixer_layout: QHBoxLayout
    _mixer_one: bool
    _mixer_tight: bool
    mode_btn: ModeButton
    more_menu: moretabs.Menu
    _name_seek: NameAndSeek
    _bar_edges: EdgeMatch   # seek slider and "What others hear" meter end in line
    np_name: QLabel
    np_time: QLabel
    out_meter: Meter
    _packs_menu: Any
    _pad_scroll: Any
    _card_slider: QSlider
    _cards_menu: EndMenu
    _rows_menu: EndMenu
    _pad_size_wait: QTimer
    _pads_home: Any
    _pads_scroll: Any
    _pages: QStackedWidget
    pill: QPushButton
    playing_row: QWidget
    _pp_icon: str | None
    radio: RadioTab | RadioOff | TabLoading   # (TabLoading: not opened yet, TabControl.LAZY)
    radio_page: QStackedWidget
    _radio_steps: list
    rail: sidebar.SideRail
    search: QLineEdit
    _search_tip: Any
    _search_typed: str | None
    _search_wait: QTimer
    seek: SeekSlider
    selection: PadSelection
    _settle_until: Any
    _settle_more: bool
    setup_bar: TopBar
    _setup_cols: QGridLayout
    setup_hint: Any
    chat_hint: Any
    dev_hint: Any
    _setup_rows: Any
    setup_lbl: QLabel
    _setup_cards: Any
    _setup_narrow: Any
    setup_no: QPushButton
    setup_page: Any
    setup_show: SetupShow
    _setup_stacked: bool | None
    setup_x: QPushButton
    setup_yes: QPushButton
    _site_menu: DropdownMenu
    _sounds_lay: Any
    sounds_page: Any
    sounds_toolbar: QFrame
    speed_btn: SpeedPitchButton
    btn_repeat: QPushButton
    btn_overlap: QPushButton
    live_dock: Any
    _player_row: QFrame   # the player's own row, under Live controls and Now playing
    foot: QWidget         # the panel at the window's foot (footpanel.FootPanel)
    sounds_title: QLabel
    view_tools: QWidget   # sort, cards / list and size, on the categories' row
    size_inline: QWidget  # the size slider there, while it fits
    size_slider: QSlider
    stack_toolbar: Any    # soundsbuild: the search on a line of its own
    _sounds_left: Any
    stop_btn: QPushButton
    tab_info: dict[str, tuple[str, str]]
    tabs: SideTabs
    _tabs_area: QWidget
    _tabs_box: QWidget
    _tabs_lay: Any
    tagline: sidebar.ClickLabel
    _toolbar_hold: QWidget
    transport: Any
    _transport_vol: Any
    triggers: Any
    urgent_bar: TopBar
    urgent_btn: QPushButton
    urgent_lbl: QLabel
    urgent_prog: QProgressBar
    urgent_sub: QLabel
    _vb_setup: bool | None
    _vb_setup_asking: bool
    _video_asking: str | None
    _video_for: tuple[str | None, Path | None]
    _video_win: Any
    voice: Any
    voice_chain: Any   # voicefx.VoiceChain: the window's (Clean mic, the voices)
    clean_mic: Any     # features.voice.cleanmicpanel.CleanMicPanel, shown in Settings → Audio
    setup_clean_row: Any   # its switch on Setup, in Your mic (setupbuild._clean_line)
    setup_clean: Any
    setup_clean_cog: Any    # Mic settings: opens its settings as a pop-up
    setup_clean_card: Any   # Mic settings' pop-up, while it's open
    voice_only: QPushButton
    store: Any   # the Store tab (StoreTab), or its stand-in while switched off
    vol_mic: VolumeControl
    vol_mon: VolumeControl
    vol_sound: VolumeControl
    vol_presets: VolumePresetsButton
    hp_presets: VolumePresetsButton
    mic_presets: VolumePresetsButton
    _up_next_chip: Any
    _up_next_popup: Any
    wordmark: QLabel
    ytresults: SearchResults

    # ---- kept by Settings → Remote across openings (features/settings/addons.py)
    pocket_card: Any
    autoplay: Any   # the Autoplay tab (features/autoplay/tab.py)
    pocket: Any   # the Pocket tab (features/pocket/pockettab.py), or its stand-in when off
    pocket_offer: Any

    if TYPE_CHECKING:   # ---- what MainWindow itself provides (__init__ and its methods)
        from PySide6.QtCore import Signal
        from engine.playback.engine import Engine
        from soundboard.sounds import library
        from soundboard.sounds.library import Config, SoundMeta
        from soundboard.win.thumbbar import ThumbBar
        from soundboard.ui.window.aboutcontrol import AboutControl
        from soundboard.ui.window.enjoycontrol import EnjoyControl
        from soundboard.ui.window.buncontrol import BunControl
        from soundboard.ui.window.appearance.fitcontrol import FitControl
        from soundboard.ui.window.netcontrol import NetControl
        from soundboard.ui.window.hotkeycontrol import HotkeyControl
        from soundboard.features.sounds.imports.importcontrol import ImportControl
        from soundboard.ui.window.mainwindow import Bridge
        from soundboard.ui.player.playbackcontrol import PlaybackControl
        from soundboard.features.routing.routecontrol import RouteControl
        from soundboard.features.settings.settingscontrol import SettingsControl
        from soundboard.features.sounds.overlays.overlayeditor import OverlayEditor
        from soundboard.features.sounds.soundscontrol import SoundsControl
        from soundboard.ui.window.tabs.tabcontrol import TabControl
        from soundboard.ui.window.tickcontrol import TickControl
        from soundboard.ui.player.transportcontrol import TransportControl
        from soundboard.ui.window.windowbuild import WindowBuilder
        cfg: Config
        engine: Engine
        bridge: Bridge
        thumbbar: ThumbBar
        title: str
        _saver: library.Saver
        _save_timer: QTimer
        _quiet_save: QTimer
        _save_again: QTimer
        _save_fails: int
        _quitting: bool
        _session_ending: bool
        _shut_down: bool
        _pill_long: str
        _pill_good: bool
        device_step: Signal
        aboutctl: AboutControl
        enjoyctl: EnjoyControl
        builder: WindowBuilder
        bunctl: BunControl
        fitctl: FitControl
        netctl: NetControl
        hkctl: HotkeyControl
        impctl: ImportControl
        playctl: PlaybackControl
        routectl: RouteControl
        setctl: SettingsControl
        _overlay_editor: OverlayEditor | None
        soundctl: SoundsControl
        tabctl: TabControl
        tickctl: TickControl
        transctl: TransportControl

        def gain_for(self, m: SoundMeta, volume=None) -> float: ...
        # (the mixins', for each other)
        def toast(self, text: str, kind: str = ..., ms: int = ..., **kw) -> Any: ...
        def say(self, text: str, kind: str = ..., ms: int = ..., **kw) -> Any: ...
        def unsay(self, key: str) -> None: ...
        def set_option(self, attr: str, v, quiet: bool = False) -> None: ...
        def light_voice_on(self) -> bool: ...
        def set_light_voice(self, on: bool) -> None: ...
        def set_sending(self, on: bool) -> None: ...
        def _save_later(self) -> None: ...
        def _clean_mic_changed(self, s: dict) -> None: ...
        def _speech_changed(self, s: dict) -> None: ...
