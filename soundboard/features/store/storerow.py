"""Community sound cards and the controls shared with voice cards."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout)

from soundboard.ui.kit.visuals.art import ART_DIR
from soundboard.online.services import store
from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.features.sounds.youtube import ytahead
from soundboard.features.store import storelook
from soundboard.features.store.storeinfo import InfoLabel
from soundboard.core.userdata.trash import ago
from soundboard.ui.kit.panels.panel import HoverCard, icon_button
from soundboard.ui.kit.controls.clamplabel import ClampLabel

if TYPE_CHECKING:
    from soundboard.features.store.storetab import StoreTab

COUNT_W = "99.9k"             # the widest vote count count_text gives
# a sound's card: Play beside its name and facts, then a row of buttons
PAD_X, PAD_Y = 12, 8          # the card's padding (sides, top and bottom)
PLAY_W, PLAY_H = 48, 40       # Play (its picture only)
BTN_H = 32                    # the buttons under it
ICON_W = 36                   # Report's and Play next's (their pictures only)
GAP = 8                       # between the two rows, and between the buttons
PLAY_GAP = 12                 # Play to the words beside it


def cover_pixmap(cover: int, size: int) -> QPixmap:
    return QPixmap(str(ART_DIR / f"store-{cover}.png")).scaledToHeight(
        size, Qt.TransformationMode.SmoothTransformation)


def meta_line(s: store.Sound) -> str:
    """"by Onion Board · tavern, music", "Shared by a player", for a shared link
    "YouTube link · Shared by a player", and for one the server brought in
    "From Myinstants"."""
    from soundboard.online.services import sites
    from soundboard.sounds.soundfiles import sourceinfo
    if s.site:
        return " · ".join(filter(None, (_("From {site}", site=sites.NAMES[s.site]),
                                        _("by {name}", name=s.author) if s.author else "",
                                        s.licence)))
    site = sourceinfo.site_of(s.link) if s.is_link else None
    if s.source and site:
        return _("From {site}", site=site[1])
    who = _("by {name}", name=s.author) if s.author else _("Shared by a player")
    where = [_("{site} link", site=site[1])] if site else []
    return " · ".join([*where, who, *([", ".join(s.tags)] if s.tags else [])])


def count_text(n: int) -> str:
    """A count in at most 5 characters: 950, 4.4k, 78.4k, 337k, 1.2M."""
    if n < 1000:
        return str(n)
    if n >= 999_500:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 99_950:
        return f"{n / 1000:.0f}k"
    return f"{n / 1000:.1f}k".replace(".0k", "k")


class SoundRow(HoverCard):
    """One sound's card: Play beside its name and where it's from, then the votes,
    Report, Play next and Add. A link's Play plays it now (over a link that's playing)
    and turns Pause while it plays; Play next waits for what's playing. A voice's card
    (storevoices.VoiceRow) is laid out here too, with its picture (_lay_card)."""

    def __init__(self, s: store.Sound, tab: StoreTab, parent=None):
        super().__init__(parent)
        self._build(s, tab, meta_line(s), self.btn_play_tip(s), _("Add it to your Sounds"),
                    _("Report this sound"), line=True)

    def _hover(self, on: bool):
        super()._hover(on)
        if getattr(self.sound, "is_link", False):   # (not an upload, nor a voice)
            ytahead.hover(self, on, self.sound.link)

    def _build(self, s, tab, meta: str, play_tip: str, add_tip: str, report_tip: str,
               line: bool = False, tile=None):
        """`tile`: its picture, instead of the usual one."""
        self.sound = s
        self.state = ""   # its link in the player: "", "loading", "playing", "paused"
        self.line = line
        self._compact = False
        self._play_tip = play_tip
        # a card's picture: an emoji for what it is, on its category's colour (a click plays)
        self.tile = tile or (None if line else
                             storelook.SoundTile(s, lambda: self.btn_play.click()))
        if self.tile is not None and tile is None:
            self.tile.setToolTip(play_tip)
        # the name and the votes; where it's from, then its category and when it came
        # (one line each, ending in "…" when the card is narrow: the whole text on hover)
        self.name = ClampLabel(s.name, lines=1)
        self.name.set_full(s.name, s.name)
        # (a voice's card: up to 3 lines, so its words, 140 characters at most, can be read)
        self.info = InfoLabel(s, meta) if line else None
        self.meta = self.info or ClampLabel(meta, lines=3, bold=False)
        self.meta.setObjectName("hint")
        self.meta.set_full(meta, meta)
        self._meta = meta
        for lbl in (self.name, self.meta):   # (they paint their text: never markup)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl.setMinimumWidth(40)
        # (this one and Play next: the card's own even when its layout leaves them out, or
        # nothing deletes them, and the button's click kept the whole closed tab in memory)
        self.where = QLabel(self)
        self.where.setObjectName("hint")
        self.where.setTextFormat(Qt.TextFormat.PlainText)
        self.btn_up = self._vote_button("like", _("I like it"))
        self.btn_up.clicked.connect(lambda: tab.vote(self, 1))
        self.btn_down = self._vote_button("dislike", _("Not for me"))
        self.btn_down.clicked.connect(lambda: tab.vote(self, -1))
        # what you can do with it
        self.btn_play = QPushButton(_("Play"))
        self.btn_play.setCheckable(True)   # (switched on while it plays)
        self.btn_play.setToolTip(play_tip)
        self.btn_play.setAccessibleName(_("Play"))
        icons.set_icon(self.btn_play, "play", "text", "on_accent")
        self.btn_play.clicked.connect(lambda: tab.play_clicked(self))
        self.btn_stop = icon_button("stop", _("Stop"), quiet=False)
        self.btn_stop.setFixedSize(32, 32)
        self.btn_stop.clicked.connect(lambda: tab.stop_clicked(self))
        self.btn_stop.hide()   # (while its link plays)
        self.btn_queue = QPushButton(_("Play next"), self)
        self.btn_queue.setToolTip(_("Queue: waits for the sounds playing to finish"))
        self.btn_queue.setAccessibleName(_("Play next"))
        icons.set_icon(self.btn_queue, "next")
        self.btn_queue.clicked.connect(lambda: tab.queue(self))
        self.btn_add = QPushButton(_("Add"))
        self.btn_add.setToolTip(add_tip)
        self.btn_add.setAccessibleName(add_tip)
        icons.set_icon(self.btn_add, "plus")
        self.btn_add.clicked.connect(lambda: tab.add(self))
        self.btn_report = icon_button("flag", report_tip)
        self.btn_report.clicked.connect(lambda: tab.report_menu(self))
        if line:
            self._lay_sound()
        else:
            self._lay_card()
        self.show_votes()

    def _lay_sound(self):
        """A sound's card: Play beside its name and facts (InfoLabel), then the votes,
        Report, Play next and Add underneath. Its category, kind and length are in the
        facts' tooltip."""
        self.where.hide()
        self.btn_play.setText("")
        self.btn_play.setFixedSize(PLAY_W, PLAY_H)
        self.btn_queue.setText("")   # (its tooltip says what it does)
        self.btn_report.setProperty("quiet", False)
        box = QVBoxLayout(self)
        box.setContentsMargins(PAD_X, PAD_Y, PAD_X, PAD_Y)
        box.setSpacing(GAP)
        top = QHBoxLayout()
        top.setSpacing(PLAY_GAP)
        if self.sound.cover:
            picture = QLabel()
            picture.setPixmap(cover_pixmap(self.sound.cover, 40))
            top.addWidget(picture)
        top.addWidget(self.btn_play)
        top.addWidget(self.btn_stop)
        labels = QVBoxLayout()
        labels.setSpacing(0)
        labels.addWidget(self.name)
        labels.addWidget(self.meta)
        top.addLayout(labels, 1)
        box.addLayout(top)

        actions = QHBoxLayout()
        actions.setSpacing(GAP)
        for b in (self.btn_up, self.btn_down, self.btn_report, self.btn_queue, self.btn_add):
            b.setObjectName("storetool")
            b.setFixedHeight(BTN_H)
            if b in (self.btn_report, self.btn_queue):
                b.setFixedWidth(ICON_W)
            actions.addWidget(b)
        if not self.sound.site:
            box.addLayout(actions)
            return
        # another site's sound: the store has no votes or reports for it, so what's left
        # fits beside its name
        for b in (self.btn_up, self.btn_down, self.btn_report):
            b.hide()
        top.addLayout(actions)

    def _lay_card(self):
        """A voice's card: its picture, name and votes, where it's from and when it came,
        then its buttons in a row."""
        g = QGridLayout(self)
        g.setContentsMargins(10, 10, 10, 10)
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(4)
        assert self.tile is not None   # (a card always has its picture)
        g.addWidget(self.tile, 0, 0, 2, 1, Qt.AlignmentFlag.AlignTop)
        top = QHBoxLayout()
        top.setSpacing(4)
        top.addWidget(self.name, 1)
        top.addWidget(self.btn_up)
        top.addWidget(self.btn_down)
        g.addLayout(top, 0, 1)
        g.addWidget(self.meta, 1, 1, Qt.AlignmentFlag.AlignTop)
        acts = QHBoxLayout()
        acts.setSpacing(6)
        for b in (self.btn_play, self.btn_stop, self.btn_queue, self.btn_add):
            acts.addWidget(b)
        acts.addStretch(1)
        acts.addWidget(self.where)   # (by the buttons: the words above get the card's width)
        acts.addWidget(self.btn_report)
        g.addLayout(acts, 2, 0, 1, 2)
        g.setColumnStretch(1, 1)

    def set_where(self, cat: str, created: int):
        """Its category and when it came: "Memes · 3 days ago"."""
        self.where.setText(" · ".join(w for w in (cat, ago(created) if created else "") if w))
        if self.info is not None:   # (the whole sentence is their tooltip)
            self.info.set_when(cat, created)

    def compact(self, on: bool):
        """A narrow card: its buttons show their pictures only (the words their
        tooltips), so the last one never goes past the card's edge."""
        if on == self._compact:
            return
        self._compact = on
        if self.line:
            self.btn_add.setText("" if on else _("Add"))
            return
        for b, text in ((self.btn_play, self._play_word()), (self.btn_queue, _("Play next")),
                        (self.btn_add, _("Add"))):
            b.setText("" if on else text)
        self.btn_queue.setToolTip(_("Play next") if on
                                  else _("Queue: waits for the sounds playing to finish"))

    @staticmethod
    def btn_play_tip(s: store.Sound) -> str:
        return _("Play it now")

    def _play_word(self) -> str:
        if self.state == "playing":
            return _("Pause")
        if self.state == "paused":
            return _("Resume")
        return _("Stop") if self.btn_play.isChecked() and not self.state else _("Play")

    def playing_look(self, on: bool):
        """A sample to your headphones: Play turns Stop (and the picture's bars bounce)
        while it plays. The switched-on button is drawn in the accent with on_accent ink
        (a quiet one on the card was black on near-black in Amber Terminal)."""
        with _blocked(self.btn_play):
            self.btn_play.setChecked(on)
        self._play_icon()
        self.btn_play.setText("" if self._compact or self.line
                              else _("Stop") if on else _("Play"))
        self.btn_play.setToolTip(_("Stop") if on else self._play_tip)
        self.btn_play.setAccessibleName(_("Stop") if on else _("Play"))
        if self.tile is not None:
            self.tile.set_playing(on)

    def link_look(self, state: str):
        """Its link in the player: Play is switched on while it loads and plays, says
        Pause while it plays and Resume while it's paused, and Stop shows beside it."""
        self.state = state
        live = state in ("playing", "paused")
        with _blocked(self.btn_play):
            self.btn_play.setChecked(bool(state))
        self._play_icon()
        word = self._play_word()
        self.btn_play.setText("" if self._compact or self.line else word)
        self.btn_play.setToolTip(word if live else self._play_tip)
        self.btn_play.setAccessibleName(word)
        self.btn_stop.setVisible(live)
        if self.tile is not None:
            self.tile.set_playing(state == "playing")

    def _play_icon(self):
        name = ("pause" if self.state == "playing" else "play" if self.state
                else "stop" if self.btn_play.isChecked() else "play")
        icons.set_icon(self.btn_play, name, "text", "on_accent")

    def _vote_button(self, icon: str, tip: str) -> QPushButton:
        b = QPushButton()
        b.setObjectName("votebutton")
        b.setProperty("quiet", True)
        b.setCheckable(True)
        icons.set_icon(b, icon, "muted", "on_accent")
        b.setToolTip(tip)
        b.setAccessibleName(tip)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        return b

    def show_votes(self):
        s = self.sound
        for b, n, on in ((self.btn_up, s.up, s.mine == 1), (self.btn_down, s.down, s.mine == -1)):
            b.setText(count_text(n))
            b.setChecked(on)
            # Voice cards reserve the widest count. Sound cards share the available space.
            if not self.line and not b.property("steady"):
                b.setProperty("steady", True)
                was = b.text()
                b.setText(COUNT_W)
                b.setMinimumWidth(b.sizeHint().width())
                b.setText(was)
        self.btn_up.setAccessibleName(_("I like it ({n})", n=s.up))
        self.btn_down.setAccessibleName(_("Not for me ({n})", n=s.down))


class _blocked:
    """Signals off on a widget for a `with` block."""

    def __init__(self, w):
        self.w = w

    def __enter__(self):
        self.was = self.w.blockSignals(True)

    def __exit__(self, *_exc):
        self.w.blockSignals(self.was)
