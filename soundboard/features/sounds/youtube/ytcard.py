"""One web search hit's card (`ResultRow`): its picture (`Thumb`: the length, and one tag
for whatever is going on: a download's progress, playing), title, channel, views and
Play / Preview / Add. The picture is the only place that says how far a download is: the
buttons keep their words and their size, so nothing on a card ever moves or is cut off."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPixmap, qGray
from PySide6.QtWidgets import (QBoxLayout, QHBoxLayout, QPushButton, QSizePolicy, QVBoxLayout,
                               QWidget)

from soundboard.core import jobprogress
from soundboard.ui.kit.appearance import theme
from soundboard.online.youtube import ytdl
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import HoverCard
from soundboard.ui.kit.widgets import fmt_time, paint_now_playing
from soundboard.i18n import _, ngettext
from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.features.sounds.youtube import ytahead
from soundboard.features.sounds.youtube.ytlabels import ClampLabel, StatsLabel, TitleLabel

THUMB_W, THUMB_H = 128, 72   # the pictures' shape (16:9); they fill the card's width
BTN_H = 34        # the three buttons' height, and the width of one with only an icon
ICON_BTN_W = 38
SCRIM = QColor(0, 0, 0, 190)   # behind words on a picture: white reads on any of them


class Thumb(QWidget):
    """A result's picture: fills the card's width at 16:9 with rounded corners, a
    wave icon until the picture arrives."""

    def __init__(self):
        super().__init__()
        self._pm: QPixmap | None = None
        self._scaled: QPixmap | None = None   # _pm at this size: not scaled per paint
        self.now = ""   # "playing" / "paused" while it's the one in the player
        self.time = ""  # its length, in the corner
        self.note = ""  # a word for a moment ("Didn't add"), in the tag's place
        self.progress_stage = ""
        self.progress_frac = 0.0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        return round(w * THUMB_H / THUMB_W)

    def sizeHint(self) -> QSize:
        return QSize(THUMB_W, THUMB_H)

    def minimumSizeHint(self) -> QSize:
        return QSize(THUMB_W, THUMB_H)

    def set_pixmap(self, pm: QPixmap):
        self._pm, self._scaled = pm, None
        self.update()

    def has_picture(self) -> bool:
        return self._pm is not None

    def paintEvent(self, e):
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, w, h), 8, 8)
        p.setClipPath(path)
        if self._pm is None:
            p.fillPath(path, QColor(128, 128, 128, 40))   # reads on light and dark
            # the theme's colour now (it was fixed when the card was made), centred by
            # its size on screen, not its pixel count (off-centre on a scaled screen)
            icons.icon("wave", "muted").paint(p, QRect((w - 32) // 2, (h - 32) // 2, 32, 32))
        else:
            # scaled to the screen's real pixels, so it isn't stretched (soft) at 125 %
            dpr = self.devicePixelRatioF()
            pw, ph = round(w * dpr), round(h * dpr)
            pm = self._scaled
            if pm is None or pm.devicePixelRatio() != dpr or not (
                    pm.width() >= pw and pm.height() >= ph and
                    (pm.width() == pw or pm.height() == ph)):
                pm = self._scaled = self._pm.scaled(pw, ph,
                                                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                                    Qt.TransformationMode.SmoothTransformation)
                pm.setDevicePixelRatio(dpr)
            size = pm.deviceIndependentSize()
            p.drawPixmap(QPointF((w - size.width()) / 2, (h - size.height()) / 2), pm)
        room = w - 16.0   # 8 px in from both sides
        if self.time:
            self._chip(p, self.time, w - 8, h - 8, room, right=True, bottom=True)
        if self.now:
            paused = self.now == "paused"
            self._chip(p, _("Paused") if paused else _("Playing"), 8, h - 8,
                       room - (self._chip_w(p, self.time) + 6 if self.time else 0),
                       bottom=True, mark="paused" if paused else "playing")
        if self.progress_stage or self.note:
            self._paint_progress(p, w, h, room)
        p.end()

    def _chip_font(self, p: QPainter):
        f = self.font()
        f.setBold(True)
        p.setFont(f)

    def _chip_w(self, p: QPainter, text: str, mark: str = "") -> float:
        self._chip_font(p)
        return QFontMetricsF(p.font()).horizontalAdvance(text) + 14 + (17 if mark else 0)

    def _chip(self, p: QPainter, text: str, x: float, y: float, room: float, *,
              right: bool = False, bottom: bool = False, mark: str = ""):
        """A few words on a dark tag from the corner (x, y), `mark` drawn before them; cut
        with "…" past `room`."""
        w = min(self._chip_w(p, text, mark), room)
        h = round(QFontMetricsF(p.font()).height()) + 6
        box = QRectF(x - w if right else x, y - h if bottom else y, w, h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(SCRIM)
        p.drawRoundedRect(box, 6, 6)
        words = box.adjusted(7, 0, -7, 0)
        if mark:
            m = QRectF(words.left(), box.center().y() - 6, 12, 12)
            white = QColor("#ffffff")
            if mark == "playing":
                paint_now_playing(p, m.adjusted(0, 1, 0, -1), white)
            elif mark == "paused":
                p.setBrush(white)
                for dx in (1.5, 7.0):
                    p.drawRoundedRect(QRectF(m.left() + dx, m.top() + 1, 3.5, 10), 1, 1)
            else:
                icons.icon(mark, "#ffffff").paint(p, m.toRect().adjusted(-1, -1, 1, 1))
            words.setLeft(words.left() + 17)
        p.setPen(QColor("#ffffff"))
        shown = QFontMetricsF(p.font()).elidedText(text, Qt.TextElideMode.ElideRight,
                                                   words.width() + 0.5)
        p.drawText(words, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, shown)

    def _paint_progress(self, p: QPainter, w: int, h: int, room: float):
        """What's going on with its download, as one tag in the top corner, and how far as
        a line along the bottom edge once there's something to measure."""
        stage = self.progress_stage
        if not stage:
            self._chip(p, self.note, 8, 8, room, mark="warn")
            return
        word, mark = {"parsing": (_("Getting it…"), "search"),
                      "processing": (_("Processing…"), "wave"),
                      "queued": (_("Queued"), "clock")}.get(
            stage, (f"{self.progress_frac * 100:.0f}%", "download"))
        self._chip(p, word, 8, 8, room, mark=mark)
        if stage not in ("downloading", "processing"):
            return   # nothing measured yet: no line that would look stuck
        p.setPen(Qt.PenStyle.NoPen)
        accent = QColor(theme.T["accent"])
        # a dark accent (Retro 98's navy) can't be seen on a dark track
        p.setBrush(SCRIM if qGray(accent.rgb()) > 70 else QColor(255, 255, 255, 200))
        p.drawRect(QRectF(0, h - 4, w, 4))
        fill_w = w * self.progress_frac   # one bar for the whole job (jobprogress)
        p.setBrush(accent)
        p.drawRect(QRectF(0, h - 4, max(4.0, fill_w), 4))

    def set_note(self, note: str):
        if note != self.note:
            self.note = note
            self.update()

    def set_time(self, text: str):
        if text != self.time:
            self.time = text
            self.update()

    def set_progress(self, stage: str, frac: float):
        changed = (stage != self.progress_stage
                   or abs(frac - self.progress_frac) > 0.01)
        self.progress_stage = stage
        self.progress_frac = frac
        if changed:
            self.update()

    def set_now(self, now: str):
        changed, self.now = now != self.now, now
        if changed or now == "playing":
            self.update()   # bouncing bars: every tick while it plays


class ResultRow(HoverCard):
    """One hit as a card: picture, title, channel and length, Play and Add. `wide`: a
    pasted link's one card, picture beside the words (stacked when there's no room)."""
    play = Signal(object)
    preview = Signal(object)
    add = Signal(object)
    WIDE_MIN_W = 560      # narrower than this, a wide card stacks like the others
    WIDE_THUMB_W = 340
    WIDE_STACKED_THUMB_H = 190

    def __init__(self, r: ytdl.Result, wide: bool = False):
        self._ready = False   # (a style change can reach it before it's built)
        super().__init__()
        self.result = r
        self.wide = wide
        self._side: bool | None = None   # a wide card: picture beside the words (resizeEvent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setProperty("own_space", True)   # Space plays / pauses this one (spacekey.py)
        self.setAccessibleName(r.title)
        self.thumb = Thumb()
        self.title = TitleLabel(r.title)
        if wide:   # the style sheet sets the font: a setFont() would be undone
            self.title.setStyleSheet("font-size:12.5pt; font-weight:700;")
        self.playlist = r.source == ytdl.PLAYLIST   # Open lists its videos, no Play / Add
        # channel names come from YouTube: painted as plain text
        # a playlist's: how many videos it has, first so a long channel name can't cut
        # it off ("Playlist" when the search didn't say)
        sub = ((ngettext("{n} video", "{n} videos", r.videos) if r.videos else _("Playlist"),
                r.channel) if self.playlist else (r.channel,))
        if not self.playlist:
            self.thumb.set_time(fmt_time(r.seconds) if r.seconds else "")
        self.sub = ClampLabel(" · ".join(x for x in sub if x), lines=1, bold=False)
        self.sub.setObjectName("muted")
        self.stats = StatsLabel()
        self.stats.setObjectName("muted")
        self.btn_play = QPushButton(_("Play"))
        self.btn_play.setObjectName("cardplay")
        self.btn_play.setToolTip(_("Download its audio and play it once (it isn't kept)"))
        self.btn_play.clicked.connect(lambda: self.play.emit(self.result))
        # Preview: to your headphones only, to hear a sound you don't know yet first
        self.btn_preview = QPushButton()
        self.btn_preview.setObjectName("cardpreview")
        self.previewing = False
        self.btn_preview.setFixedSize(ICON_BTN_W, BTN_H)
        self.btn_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_preview.clicked.connect(lambda: self.preview.emit(self.result))
        if r.source == ytdl.PLAYLIST:   # (no setVisible(True) before it has a parent: it flashes)
            self.btn_preview.hide()
        self.btn_add = QPushButton(_("Add"))
        self.btn_add.setObjectName("cardadd")
        self.btn_add.clicked.connect(lambda: self.add.emit(self.result))
        if self.playlist:   # (play: SearchResults opens it)
            self.btn_play.setText(_("Open"))
            self.btn_play.setToolTip(_("Show its videos, to add some or all of them"))
            # (add: SearchResults lists it, then queues)
        for b in (self.btn_play, self.btn_add):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(BTN_H)
        self._wordy: tuple[bool, bool] | None = None   # words on (Play, Add): _fit_buttons
        self._listing = False   # a playlist's Add all is listing its videos
        self.fill = -1.0        # the download's 0..1 (or -1: none), shown in its button
        self._job = jobprogress.JobProgress()   # every step of it on that one bar
        self._tip = ""          # its words: the buttons' tooltip while it downloads
        self._queued_tip = ""   # a playlist's, once its videos are queued

        self.text_box = QVBoxLayout()
        self.text_box.setSpacing(4)
        self.text_box.addStretch(0)
        self.text_box.addWidget(self.title)
        meta = QHBoxLayout()   # the channel, and its counts at the other end
        meta.setSpacing(10)
        meta.addWidget(self.sub, 1, Qt.AlignmentFlag.AlignTop)
        meta.addWidget(self.stats, 0, Qt.AlignmentFlag.AlignTop)
        self.text_box.addLayout(meta)
        self._gap_at = self.text_box.count()   # room to spare goes over the buttons, or
        self.text_box.addStretch(1)            # round the lot beside a wide card's picture
        self.text_box.addSpacing(6)
        # always one row, each button always the same size in it (_fit_buttons)
        buttons = self.buttons = QHBoxLayout()
        buttons.setSpacing(8)
        for b in (self.btn_play, self.btn_preview, self.btn_add):
            buttons.addWidget(b)
        if wide:
            buttons.addStretch(1)
        self.text_box.addLayout(buttons)
        self.text_box.addStretch(0)
        box = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        box.setContentsMargins(10, 10, 10, 10)
        box.setSpacing(16 if wide else 10)
        box.addWidget(self.thumb)
        box.addLayout(self.text_box, 1)
        # set_stats shows the label when metadata exists. Adopt it first so each
        # search result cannot flash a tiny standalone window on the desktop.
        self.stats.set_stats(r)
        self._busy: set[str] = set()   # "play" / "preview" / "add" while it's fetched
        self._added = False
        self.stage = ""
        self.now = ""           # "playing" / "paused": it's the one in the player
        self._style()
        self.setProperty("playing", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(_("Double-click to open") if self.playlist else _("Double-click to play"))
        self._ready = True

    def _style(self):
        """The card's buttons: Play the one filled with the accent, the others quiet. One
        that's busy or done changes colour and icon, never its size."""
        T = theme.T
        # High Contrast draws outlines, not fills: there the quiet ones have an edge too.
        # So do they on a card that's lit up: its colour is nearly a button's own
        lit = self.property("hovered") or bool(self.now) or self.hasFocus()
        edge = T["border_hi"] if lit or not theme.polished() else "transparent"
        base = "border-radius:8px; padding:0px 8px; font-weight:600;"
        quiet = (f"QPushButton {{ {base} background:{T['btn']}; border:1px solid {edge};"
                 f" color:{T['text_hi']}; }}"
                 f"QPushButton:hover {{ background:{T['btn_hover']}; }}"
                 f"QPushButton:pressed {{ background:{T['btn_press']}; }}")
        main = (f"QPushButton {{ {base} background:{theme.accent_fill()};"
                f" {theme.accent_edge()} color:{T['on_accent']}; }}"
                f"QPushButton:hover {{ background:{theme.accent_fill(hover=True)}; }}"
                f"QPushButton:pressed {{ background:{T['accent']}; }}")
        held = (f"QPushButton {{ {base} background:{T['btn']}; border:1px solid {edge};"
                f" color:{T['text_hi']}; }}")
        done = (f"QPushButton {{ {base} background:transparent;"
                f" border:1px solid {T['live_border']}; color:{T['live_text']}; }}")
        for kind, b, css in (
                ("play", self.btn_play, main),
                ("preview", self.btn_preview, quiet),
                ("add", self.btn_add, done if self._added else quiet)):
            if kind in self._busy or (kind == "add" and self._listing):
                css = held
            css += f"QPushButton:focus {{ border:1px solid {T['text_hi']}; }}"
            if b.styleSheet() != css:
                b.setStyleSheet(css)
        self._words()

    def _add_words(self) -> str:
        return _("Added") if self._added else _("Add all") if self.playlist else _("Add")

    def _play_words(self) -> str:
        if self.playlist:
            return _("Open")
        return {"playing": _("Pause"), "paused": _("Resume")}.get(self.now, _("Play"))

    def _words(self):
        """The buttons' words, icons and tooltips for what they do now. One without room
        for its words shows only its icon and says them in its tooltip and name."""
        play_on, add_on = self._wordy or (True, True)
        words = self._play_words()
        held = "play" in self._busy
        self.btn_play.setText(words if play_on else "")
        self.btn_play.setAccessibleName(words)
        icons.set_icon(self.btn_play, "clock" if held else "list" if self.playlist else
                       "pause" if self.now == "playing" else "play",
                       "accent" if held else "on_accent", size=14)
        self.btn_play.setToolTip(
            self._tip if held else
            _("Show its videos, to add some or all of them") if self.playlist else
            _("Pause it") if self.now == "playing" else
            _("Carry on playing it") if self.now == "paused" else
            _("Download its audio and play it once (it isn't kept)"))
        self._preview_words()
        words = self._add_words()
        self.btn_add.setText(words if add_on else "")
        self.btn_add.setAccessibleName(words)
        icons.set_icon(self.btn_add, "check" if self._added else
                       "clock" if "add" in self._busy or self._listing else "plus",
                       "live_text" if self._added else
                       "accent" if "add" in self._busy or self._listing else "text_hi", size=16)
        self.btn_add.setToolTip(
            self._queued_tip or _("It's in your sounds now") if self._added else
            self._tip if "add" in self._busy else
            _("Add all its videos to your sounds, without opening it") if self.playlist else
            _("Download its audio and add it to your sounds"))

    @staticmethod
    def _need(b: QPushButton, *words: str) -> int:
        """The width `b` needs for the longest of the `words` it will ever show."""
        fm = b.fontMetrics()
        return max(fm.horizontalAdvance(w) for w in words) + 16 + 2 + 28   # padding, edge, icon

    def _fit_buttons(self, room: int):
        """Which buttons have room for their words, and how wide each is: by the longest
        words each ever shows, so a state never changes a width."""
        play = self._need(self.btn_play, *([_("Open")] if self.playlist else
                                           [_("Play"), _("Pause"), _("Resume")]))
        add = self._need(self.btn_add, _("Add all") if self.playlist else _("Add"), _("Added"))
        gap = self.buttons.spacing()
        room -= gap if self.playlist else 2 * gap + ICON_BTN_W
        if self.wide and play + add <= room:   # one big card: as wide as their words
            widths, wordy = (max(play, 120), max(add, 120)), (True, True)
            if sum(widths) > room:
                widths = (play, add)
        elif play + add <= room:   # what's left over is shared
            extra = room - play - add
            widths, wordy = (play + extra - extra // 2, add + extra // 2), (True, True)
        else:
            widths, wordy = (room - ICON_BTN_W, ICON_BTN_W), (play <= room - ICON_BTN_W, False)
        for b, w in zip((self.btn_play, self.btn_add), widths):
            if b.minimumWidth() != w or b.maximumWidth() != w:
                b.setFixedWidth(max(ICON_BTN_W, w))
        if wordy != self._wordy:
            self._wordy = wordy
            self._words()

    def minimumSizeHint(self) -> QSize:
        # the buttons' fixed widths follow the card's: they mustn't hold it wide
        return QSize(THUMB_W, super().minimumSizeHint().height())

    def _text_room(self) -> int:
        lay = self.layout()
        assert lay is not None
        m = lay.contentsMargins()
        room = self.contentsRect().width() - m.left() - m.right()   # (inside the card's edge)
        if self.wide and self.width() >= self.WIDE_MIN_W:
            room -= self.WIDE_THUMB_W + lay.spacing()
        return room

    def _fit(self):
        room = self._text_room()
        self._fit_buttons(room)
        self.stats.fit(room * 3 // 5 if self.sub.full else room)

    def changeEvent(self, e):
        super().changeEvent(e)   # another font (a theme's) needs other widths
        if e.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange) and self._ready:
            self._fit()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()
        if self.wide:   # beside each other when there's room, stacked when not
            side = self.width() >= self.WIDE_MIN_W
            if side != self._side:
                self._side = side
                for i, n in ((0, side), (self._gap_at, not side),
                             (self.text_box.count() - 1, side)):
                    self.text_box.setStretch(i, int(n))
                lay = self.layout()
                assert isinstance(lay, QBoxLayout)   # made in __init__
                lay.setDirection(QBoxLayout.Direction.LeftToRight if side
                                 else QBoxLayout.Direction.TopToBottom)
                if side:
                    self.thumb.setFixedWidth(self.WIDE_THUMB_W)
                    self.thumb.setMaximumHeight(16777215)
                else:   # a narrow window: the buttons stay in sight (the picture is cropped)
                    self.thumb.setMinimumWidth(0)
                    self.thumb.setMaximumWidth(16777215)
                    self.thumb.setMaximumHeight(self.WIDE_STACKED_THUMB_H)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        lay = self.layout()
        return lay.heightForWidth(w) if lay is not None else -1

    def mouseDoubleClickEvent(self, e):
        if not busy.is_busy(self.btn_play):
            self.play.emit(self.result)
        super().mouseDoubleClickEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if not busy.is_busy(self.btn_play):
                self.play.emit(self.result)
            e.accept()
            return
        super().keyPressEvent(e)

    def _btn(self, kind: str) -> QPushButton:
        return {"add": self.btn_add, "preview": self.btn_preview}.get(kind, self.btn_play)

    def _preview_words(self):
        """Its icon and words: headphones (Preview) or Stop while it plays to you."""
        b = self.btn_preview
        words = _("Stop listening") if self.previewing else _("Preview (only you hear it)")
        b.setToolTip(words)
        b.setAccessibleName(words)
        icons.set_icon(b, "clock" if "preview" in self._busy else
                       "stop" if self.previewing else "headphones",
                       "accent" if self.previewing or "preview" in self._busy else "text_hi",
                       size=16)

    def set_previewing(self, on: bool):
        """Its Preview is playing to your headphones (on) or not: the button says so."""
        if on == self.previewing:
            return
        self.previewing = on
        self._style()

    def set_now(self, now: str):
        """"playing" / "paused" while it's the one in the player, "" when it isn't:
        the picture shows it, the card is outlined and Play becomes Pause / Resume."""
        self.thumb.set_now(now)
        if now == self.now:
            return
        self.now = now
        self.setProperty("playing", bool(now))
        self.style().unpolish(self)
        self.style().polish(self)
        self._style()   # (the card lit up or not: its buttons' edges, and the words)

    def _hover(self, on: bool):
        was = self.property("hovered")
        super()._hover(on)
        if was != on and self._ready:
            self._style()
            ytahead.hover(self, on and not self.now and not self._busy, self.result.url)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._style()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._style()

    def _hold(self, kind: str, stage: str, tip: str):
        self._busy.add(kind)
        busy.set_busy(self._btn(kind), True)
        self._say(stage, tip)

    def _say(self, stage: str, tip: str):
        """The download is at `stage`: the picture shows it, the busy buttons' tooltips
        say it."""
        self.stage, self._tip = stage, tip
        self.thumb.set_note("")
        self.thumb.set_progress(stage, max(self.fill, 0.0))
        self._style()

    def set_busy(self, kind: str):
        """Its audio is being fetched: the picture shows how far, and that button takes no
        clicks until set_done."""
        if kind in self._busy or (kind == "add" and self._added):
            return
        if not self._busy:
            self.fill = 0.0
            self._job.reset()
            self.stage, self._tip = "parsing", _("Parsing video…")
        self._hold(kind, self.stage, self._tip)

    def set_queued(self, kind: str):
        """This card waits for another download to finish first."""
        if kind == "add" and self._added:
            return
        self.fill = -0.5
        self._hold(kind, "queued", _("Queued: waiting for current download to finish…"))

    def set_progress(self, frac):
        """0..1 of its audio downloaded, 'parsing', or below 0 / 'processing' while converted."""
        if not self._busy:
            return
        # each step continues the last one's bar: it never fills up and starts again
        value = self._job.update(frac)
        stage = self._job.stage
        if stage == "parsing":
            self.fill = value or -0.5
            self._say(stage, _("Parsing video…"))
        elif stage == "processing":
            self.fill = value
            self._say(stage, _("Processing audio…"))
        elif stage == "downloading":
            self.fill = value
            self._say(stage, _("Downloading audio · {value:.0f}%", value=value * 100))

    def _failed(self, words: str):
        """Said on the picture for a moment, where the progress was."""
        self.thumb.set_note(words)
        QTimer.singleShot(busy.FLASH_MS, self.thumb, lambda: self.thumb.set_note(""))

    def set_done(self, kind: str, ok: bool):
        held = kind in self._busy
        self._busy.discard(kind)
        if not self._busy:
            self.stage = ""
            self.fill = -1.0
            self.thumb.set_progress("", 0.0)
        if held:
            if kind == "add" and ok:
                self._added = True   # added once is enough: it stays held
            else:
                busy.set_busy(self._btn(kind), False)
                if not ok:
                    self._failed(_("Didn't add") if kind == "add" else _("Didn't play"))
        self._style()

    def set_listing(self, on: bool, failed: bool = False):
        """A playlist's Add all: its videos are being listed (on) or that's over."""
        self._listing = on
        busy.set_busy(self.btn_add, on)
        self.thumb.set_progress("parsing" if on else "", 0.0)
        if failed:
            self._failed(_("Didn't add"))
        self._style()

    def set_queued_all(self, n: int):
        """A playlist's Add all: its `n` videos are in the download queue now."""
        self._added = True
        self._queued_tip = _("Its videos are on their way to your sounds")
        self.thumb.set_time(ngettext("✓ {n} queued", "✓ {n} queued", n))
        busy.set_busy(self.btn_add, True)
        self._style()

    def set_thumb(self, pm: QPixmap):
        self.thumb.set_pixmap(pm)

    def set_result(self, r: ytdl.Result):
        """A pasted link's card, shown before its look-up was back: its name, channel,
        length and counts now (same link, so a Play / Add already going keeps going)."""
        self.result = r
        self.setAccessibleName(r.title)
        self.title.set_full(r.title)
        self.sub.set_full(r.channel)
        self.thumb.set_time(fmt_time(r.seconds) if r.seconds else "")
        self.stats.set_stats(r)
        self._fit()
