"""The setup guide's "Your sound library" step: how much room sounds take. Three choices
with Bun on them (quality.LIBRARY_PRESETS: a studio, a desk at home, out with a boombox),
and behind a pill the two settings they're made of: the Sound quality (quality.
SOUND_QUALITIES) and whether files from the PC are copied in or linked
(Config.copy_local_sounds), and the space limit (sounds.space). All are applied as
they're picked, as in Settings > Storage.
Mixed into SetupWizard."""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QRadioButton, QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.ui.bun.draw import bunposes
from soundboard.ui.bun.alive.bunnywidget import BunnyWidget
from soundboard.ui.kit.panels import panel
from soundboard.ui.kit.controls.choicetile import ChoiceTile, FoldPill
from soundboard.ui.kit.panels.panellayouts import Flow
from soundboard.features.setup.wizard.wizardkit import (BUN_H, BUN_PAD, CONTENT_W, HEADER_GAP,
                                           SECTION_GAP, SETTLE_MS, TILE_GAP, WizardStep,
                                           _card, _header, _label, _section, tile_h)

ART_H = 96   # Bun's picture on a choice
CHOICE_W = (CONTENT_W - 2 * TILE_GAP) // 3
POSE = {"best": "studio", "balanced": "desk", "small": "boombox"}


def choice_names() -> dict[str, str]:
    return {"best": _("Best quality"), "balanced": _("Balanced"), "small": _("Save space")}


def choice_words(key: str) -> str:
    """What the picked choice means, under the choices ("" : their own mix)."""
    return {
        "best": _("Every sound is kept exactly as it came. Takes the most room."),
        "balanced": _("MP3s that sound the same in Discord and games, at a fraction of "
                      "the size."),
        "small": _("Small MP3s, and files from your PC are linked, not copied: takes the "
                   "least room."),
    }.get(key, _("Your own mix: it's under Choose myself."))


class LibraryStep(WizardStep):
    """SetupWizard's sound library page and its choices."""

    def _page_library(self) -> QWidget:
        from soundboard.online.network import quality
        p = QWidget()
        v = QVBoxLayout(p)
        v.addLayout(_header(_("Your sound library"),
                            _label(_("How much room can your sounds take?<br>Not sure? Keep "
                                     "<b>Balanced</b>. Change it later in <b>Settings</b>.")),
                            BunnyWidget("headphones", height=BUN_H, pad=BUN_PAD)))
        v.addSpacing(HEADER_GAP)
        v.addWidget(_section(_("Pick one")))
        v.addSpacing(6)
        g = QGridLayout()
        g.setContentsMargins(0, 0, 0, 0)
        g.setSpacing(TILE_GAP)
        self.library_group = QButtonGroup(p)
        self.library_tiles: dict[str, ChoiceTile] = {}
        names = choice_names()
        for i, key in enumerate(quality.LIBRARY_PRESETS):
            tile = ChoiceTile(names[key], "folder", CHOICE_W, 10,
                              sub=quality.song_words(quality.LIBRARY_PRESETS[key][0]),
                              art=lambda h, dpr, k=key: bunposes.pose_pixmap(POSE[k], h, dpr),
                              art_h=ART_H)
            tile.outlined = True   # an edge when not picked (High Contrast: page = tile colour)
            tile.clicked.connect(lambda __=False, k=key: self._pick_library(k))
            self.library_group.addButton(tile)
            self.library_tiles[key] = tile
            g.addWidget(tile, 0, i)
        g.setColumnStretch(3, 1)
        tile_h(list(self.library_tiles.values()))
        v.addLayout(g)
        v.addSpacing(8)
        self.library_words = QLabel()
        self.library_words.setObjectName("hint")
        self.library_words.setWordWrap(True)
        v.addWidget(self.library_words)
        v.addSpacing(SECTION_GAP)
        self.library_fold = FoldPill(
            _("Choose myself: quality, copy or link, space limit"), "sliders")
        self.library_fold.toggled.connect(self._fold_library)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.library_fold)
        row.addStretch(1)
        v.addLayout(row)
        v.addSpacing(8)
        v.addWidget(self._library_card())
        v.addStretch(1)
        self._library_syncing = False
        self._sync_library()
        return p

    def _library_card(self) -> QFrame:
        """Behind the pill: the Sound quality, the copy-or-link switch and the space
        limit."""
        from soundboard.online.network import quality
        card, cl = _card(14, 8, roomy=False)
        self.library_card = card
        cl.addWidget(_section(_("Sound quality")))
        cl.addWidget(panel.hint_label(_("New sounds are saved like this. Your friends in "
                                        "voice chat can't hear a difference above Small.")))
        flow = Flow(gap=8)
        self.quality_group = QButtonGroup(card)
        self.quality_buttons: dict[str, QRadioButton] = {}
        for key, label in quality.SOUND_QUALITIES.items():
            b = QRadioButton(label)
            b.setToolTip(quality.song_words(key))
            b.toggled.connect(lambda on, k=key: on and self._pick_quality(k))
            self.quality_group.addButton(b)
            self.quality_buttons[key] = b
            flow.addWidget(b)
        holder = QWidget()
        holder.setLayout(flow)
        cl.addWidget(holder)
        self.quality_size = panel.hint_label("")
        cl.addWidget(self.quality_size)
        cl.addSpacing(6)
        self.chk_copy = QCheckBox(_("Copy files from my PC into Onion Board"))
        self.chk_copy.toggled.connect(self._pick_copy)
        cl.addWidget(self.chk_copy)
        self.copy_words = panel.hint_label("")
        cl.addWidget(self.copy_words)
        cl.addSpacing(6)
        from soundboard.ui.kit.librarysize import LimitSlider
        cl.addWidget(_section(_("Space limit")))
        self.limit_slider = LimitSlider(self.win.cfg.library_cap_gb)
        self.limit_slider.changed.connect(self._pick_limit)
        cl.addWidget(self.limit_slider)
        self.limit_words = panel.hint_label("")
        cl.addWidget(self.limit_words)
        card.hide()
        return card

    # ------------------------------------------------------------------ choices
    def _apply_library(self, sound_quality: str, copy: bool):
        from soundboard.online.network import quality
        if quality.current.sound_quality != sound_quality:
            self.win.set_option("data", quality.change(**quality.quality_fields(sound_quality)))
        if self.win.cfg.copy_local_sounds != copy:
            self.win.set_option("copy_local_sounds", copy)
        self._sync_library()

    def _pick_library(self, key: str):
        from soundboard.online.network import quality
        self._apply_library(*quality.LIBRARY_PRESETS[key])

    def _pick_quality(self, key: str):
        if not self._library_syncing:
            self._apply_library(key, self.win.cfg.copy_local_sounds)

    def _pick_copy(self, on: bool):
        from soundboard.online.network import quality
        if not self._library_syncing:
            self._apply_library(quality.current.sound_quality, on)

    def _pick_limit(self, gb: int):
        if not self._library_syncing:
            self.win.set_option("library_cap_gb", gb)
            self._sync_library()

    def _sync_library(self):
        """The page shows the settings as they are: the preset they make ticked (none, and
        Choose myself open, for their own mix), the quality, the switch and the words."""
        from soundboard.online.network import quality
        self._library_syncing = True
        try:
            q, copy = quality.current.sound_quality, self.win.cfg.copy_local_sounds
            key = quality.preset_of(q, copy)
            self.library_group.setExclusive(False)   # (so none can be ticked)
            for k, tile in self.library_tiles.items():
                tile.setChecked(k == key)
            self.library_group.setExclusive(True)
            self.library_words.setText(choice_words(key))
            if q in self.quality_buttons:
                self.quality_buttons[q].setChecked(True)
            self.quality_size.setText(quality.song_words(q, mp3=q != "original"))
            self.chk_copy.setChecked(copy)
            self.copy_words.setText(
                _("Your sounds are safe if the original file is moved or deleted. Uses "
                  "extra room.") if copy else
                _("Off: they're linked to the original file and take no extra room. A "
                  "sound stops working if its file is moved, renamed or deleted, or its "
                  "drive is unplugged."))
            from soundboard.ui.kit.librarysize import limit_hint
            self.limit_slider.set_gb(self.win.cfg.library_cap_gb)
            self.limit_words.setText(limit_hint(self.win.cfg.library_cap_gb))
            if not key and not self.library_fold.isChecked():
                self.library_fold.setChecked(True)
        finally:
            self._library_syncing = False

    def _fold_library(self, open_: bool):
        self.library_fold.setToolTip(_("Hide") if open_ else _("Show"))
        self.library_fold.setAccessibleDescription(self.library_fold.toolTip())
        self.library_card.setVisible(open_)
        QTimer.singleShot(SETTLE_MS, self, self._settle_size)
