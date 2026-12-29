"""The *Free sound packs* page (Sounds tab → Backup; in the tabs' place, like Settings):
ready-made boards anyone can add in one click (soundboard.sounds.boards.packs). A search box and
filter chips over a grid of small cards; a card (or its Preview) opens a small window with
what's in it and a few of its sounds as pads to try first (to your headphones only). Every
pack's samples are fetched in the background once the page is up, so they're ready."""
from __future__ import annotations

import html
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QButtonGroup, QDialog, QFrame, QHBoxLayout,
                               QLineEdit, QPushButton, QScrollArea, QStackedWidget, QVBoxLayout,
                               QWidget)

from soundboard.core.diagnostics import errors
from soundboard.sounds import library
from soundboard.sounds.boards import packs
from soundboard.online.network import net
from engine.playback.engine import SR
from soundboard.ui.bun.alive import bunacts
from soundboard.ui.window import mouseback
from soundboard.ui.kit import busy
from soundboard.ui.kit.controls.titletext import TitleText
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import CONTROL_H, hint_label, section_label
from soundboard.ui.kit.panels.panellayouts import CardGrid, Flow
from soundboard.ui.kit.layout.layouts import take_out
from soundboard.ui.kit.layout.steadyscroll import sided
from soundboard.ui.kit.plaintext import plain_tip
from soundboard.features.sounds.imports.packcards import (ADDED, CARD_MIN_W, NEW, RETRY, PackCard,
                                                          PreviewDialog, SampleButton, add_state,
                                                          has_preview, show_add)
from soundboard.features.sounds.imports.packdownloads import AddSome, PackBoard, downloads
from soundboard.i18n import _

log = logging.getLogger(__name__)

CARD_GAP = 16
MAX_COLS = 4
SEARCH_MAX_W = 480
SEARCH_BESIDE_W = 1100   # a page this wide has room for the search box beside the title
# The page is filled a piece at a time (a pack's card, one sample's tile) with this
# long a rest between pieces. Built in one go it was ~80 ms of back-to-back Qt work,
# and the audio threads wait on the UI thread through all of it: with a few sounds
# playing, blocks came 10 ms late, a skip.
STEP_GAP_MS = 4
PRESS_REST_S = 2.0   # s after a pack landed: spam clicks on Add don't become a press of Remove
# plays a sample to your headphones only at a gain (None stops it); False when it
# couldn't (no headphones set)
Play = Callable[[np.ndarray | None, float], bool]
ALL, MINE = "", "\0mine"   # the filter chips that aren't a pack tag


def matches(p: packs.Pack, words: list[str]) -> bool:
    """Every word of a search is somewhere in the pack: its name, words, categories,
    kind or (a links pack) its sounds' names."""
    hay = " ".join([p.name, p.description, p.author, *p.categories, *p.tags,
                    *(k.name for k in p.links)]).casefold()
    return all(w in hay for w in words)


def sample_key(p: packs.Pack) -> tuple:
    """Which samples a pack's are (a changed preview, or first links, are new ones)."""
    return (p.id, p.preview_sha256, tuple(k.url for k in p.links[:packs.SAMPLES]))


class PacksDialog(QDialog):
    """`add(path)` puts a downloaded pack's sounds on the board (the window's own
    import, so it asks and reports the way dropping the zip does). `play` plays a
    pack's sample to your headphones (see Play); without it the samples don't show."""
    _listed = Signal(object, str)              # packs, why the online list wasn't read
    _sampled = Signal(object, object)          # sample_key, its samples (None: failed)
    _decoded = Signal(object, object, float, int)   # button, audio or None, gain, serial

    def __init__(self, add: Callable[[Path], None], parent=None, fetch_list: bool = True,
                 play: Play | None = None,
                 try_later: Callable[[packs.Pack], None] | None = None,
                 add_some: AddSome | None = None, board: PackBoard | None = None):
        super().__init__(parent)
        self.setObjectName("packspage")   # (themesheet: in the window, no box of its own)
        fit.watch(self)
        self._add = add
        # a links pack's sounds that failed for now: the window asks for them again
        # packs.LINK_TRY_LATER after (this page may be closed by then)
        self._try_later = try_later
        self._add_some = add_some   # a links pack's sounds onto the board as they come
        self._play = play
        # the downloads: the app's, so they go on with this page closed
        self._jobs = downloads()
        self._jobs.page = self
        self._jobs.board = board
        # pack id -> a press before this (just added) is the end of a spam of clicks
        self._press_after: dict[str, float] = {}
        self._busy = self._jobs.words   # pack id -> its Add button's words while downloading
        self._shown_pct = self._jobs.short   # ...and a card's, shorter
        self._samples: dict[tuple, list | None] = {}   # sample_key -> its samples (None: failed)
        self._sampling: set[tuple] = set()      # ...being fetched now
        self._preloads: deque[packs.Pack] = deque()   # previews still to fetch, in order
        self._preload_key: tuple | None = None   # the one being fetched now
        self._closed = False
        self.had_focus = False   # (on closing: the page it went back to takes it)
        self.preview: PreviewDialog | None = None   # the open preview
        self._playing: SampleButton | None = None
        self._serial = 0               # the newest sample pressed: an older one never plays
        self._ends = QTimer(self)      # un-lights a sample once it has played out
        self._ends.setSingleShot(True)
        self._ends.timeout.connect(self._stop)
        # the packs shown, in order: a card, or a pack whose card isn't made yet (_step)
        self._slots: list[PackCard | packs.Pack] = []
        self._fills: deque[tuple[PreviewDialog, list | None, int]] = deque()   # pads to fill
        self._stepper = QTimer(self)
        self._stepper.setSingleShot(True)
        self._stepper.setTimerType(Qt.TimerType.PreciseTimer)
        self._stepper.timeout.connect(self._step)
        self._filter = ALL
        self.setWindowTitle(_("Free sound packs"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(12)
        self._page = lay
        self._head = head = QHBoxLayout()
        head.setSpacing(12)
        # back to the board: the way out, first thing on the page (Escape does it too)
        self.btn_done = QPushButton(_("Back to my sounds"))
        icons.set_icon(self.btn_done, "nav_back")
        mouseback.mark(self.btn_done)
        self.btn_done.clicked.connect(self.accept)
        head.addWidget(self.btn_done, 0, Qt.AlignmentFlag.AlignVCenter)
        # Bun with a parcel, beside the title (running while a download is going)
        self.bun = bunacts.ActBunny(bunacts.RUN if self._busy else bunacts.PAT)
        head.addWidget(self.bun, 0, Qt.AlignmentFlag.AlignVCenter)
        title = TitleText(_("Free sound packs"))
        title.setObjectName("bigtitle")
        title.setWordWrap(True)
        head.addWidget(title, 1, Qt.AlignmentFlag.AlignVCenter)
        self.btn_share = QPushButton(_("Share a pack"))
        self.btn_share.setProperty("quiet", True)
        icons.set_icon(self.btn_share, "browser")
        self.btn_share.setToolTip(plain_tip(_(
            "Made a pack? Share it: every sound must be CC0 (free for anyone, no credit "
            "needed). Once it's checked, it shows up here for everyone.")))
        self.btn_share.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(packs.SHARE_URL)))
        if net.offline():   # (never setVisible(True): it has no parent yet)
            self.btn_share.hide()
        head.addWidget(self.btn_share, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(head)
        self.search = QLineEdit()
        self.search.setPlaceholderText(_("Search packs and sounds"))
        self.search.setAccessibleName(_("Search packs and sounds"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icons.icon("search", "muted"),
                              QLineEdit.ActionPosition.LeadingPosition)
        self.search.setMaximumWidth(SEARCH_MAX_W)
        self.search.setMinimumHeight(CONTROL_H)
        self.search.textChanged.connect(lambda _t: self._apply_filter())
        lay.addWidget(self.search)
        self.chips_box = QWidget()
        self.chips = Flow(self.chips_box, gap=8)
        self.chip_group = QButtonGroup(self)
        self.chip_group.setExclusive(True)
        self.chip_btns: dict[str, QPushButton] = {}
        lay.addWidget(self.chips_box)
        self.note = hint_label("")
        self.note.hide()
        lay.addWidget(self.note)
        # the grid, or "nothing found" in its place
        self.views = QStackedWidget()
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        bv = QVBoxLayout(self.body)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.setSpacing(0)
        self.grid_box = QWidget()
        self.list = CardGrid(self.grid_box, min_w=CARD_MIN_W, gap=CARD_GAP, max_cols=MAX_COLS)
        bv.addWidget(self.grid_box)
        bv.addStretch(1)
        self.scroll_area.setWidget(self.body)
        self.scroll_area.setMinimumSize(280, 200)
        # Keep the cards off the scroll bar
        self.scroll_area.verticalScrollBar().rangeChanged.connect(
            lambda _lo, hi: bv.setContentsMargins(sided(self.body, 0, 0, 10 if hi > 0 else 0, 0)))
        self.views.addWidget(self.scroll_area)
        self.empty = QWidget()
        ev = QVBoxLayout(self.empty)
        ev.setContentsMargins(12, 24, 12, 24)
        ev.setSpacing(8)
        self.empty_title = section_label("")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_title.setTextFormat(Qt.TextFormat.PlainText)
        ev.addWidget(self.empty_title)
        empty_hint = hint_label(_("Try another word, or show every pack."))
        empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ev.addWidget(empty_hint)
        er = QHBoxLayout()
        er.addStretch(1)
        self.btn_clear = QPushButton(_("Show every pack"))
        self.btn_clear.clicked.connect(self.clear_filter)
        er.addWidget(self.btn_clear)
        er.addStretch(1)
        ev.addLayout(er)
        ev.addStretch(1)
        self.views.addWidget(self.empty)
        lay.addWidget(self.views, 1)
        self._listed.connect(self._show)
        self._jobs.progressed.connect(self._on_progress)
        self._jobs.ended.connect(self._on_ended)
        self._jobs.added.connect(self._on_added)
        self._sampled.connect(self._on_sampled)
        self._decoded.connect(self._on_decoded)
        self._show(packs.built_in(), "")
        self.resize(780, self._tall())
        if fetch_list and net.allowed(packs.FEATURE):
            threading.Thread(target=self._read_list, daemon=True, name="pack-list").start()
        elif fetch_list:
            self._say(net.off_message(packs.FEATURE))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_search(self.width() >= SEARCH_BESIDE_W)

    def _place_search(self, beside: bool):
        """The search box beside the title, or on its own row under it."""
        if beside == (self._head.indexOf(self.search) >= 0):
            return
        if beside:
            self._page.removeWidget(self.search)
            self._head.insertWidget(self._head.indexOf(self.btn_share), self.search, 2)
            QWidget.setTabOrder(self.btn_done, self.search)   # Tab goes as it reads
        else:
            self._head.removeWidget(self.search)
            self._page.insertWidget(1, self.search)
            QWidget.setTabOrder(self.btn_share, self.search)

    def _tall(self) -> int:
        screen = fit.screen_of(self.parentWidget() or self)
        room = screen.availableGeometry().height() if screen is not None else 900
        return max(480, min(760, int(room * 0.85)))

    def _say(self, text: str):
        self.note.setText(text)
        self.note.setVisible(bool(text))

    def _read_list(self):
        try:
            busy.emit(self._listed, packs.catalog(), "")
        except Exception as e:  # noqa: BLE001 - offline, switched off, a bad list…
            log.info("couldn't read the pack list: %s", e)
            busy.emit(self._listed, None, errors.plain(e))

    # ------------------------------------------------------------------ the list
    def _show(self, found, err: str):
        if self._closed:
            return
        if err:
            busy.toast(self, html.escape(_(
                "Couldn't get the newest list of packs ({error}), so these are the ones "
                "this version knows.", error=err)), "warn")
        # don't pull a card out from under a download (a page opened while one is going
        # still gets its cards)
        if found is None or (self._busy and self._slots):
            return
        if net.offline():   # no dead Add: only packs already here (the rest are downloads)
            found = [p for p in found if p.downloaded() or add_state(p)[1] > 0
                     or add_state(p)[0] == ADDED]
        if found == [s.pack if isinstance(s, PackCard) else s for s in self._slots]:
            return   # the online list is the one shown (it usually is): nothing to redo
        # Keep the cards of packs that didn't change and make only the new ones: making
        # all of them again in the open window took about 250 ms of Qt work at once,
        # and the sound playing skipped (the audio threads wait on the UI thread).
        old = {c.pack.id: c for c in self.cards}
        slots: list[PackCard | packs.Pack] = []
        for p in found:
            c = old.get(p.id)
            if c is not None and c.pack == p:
                del old[p.id]
                slots.append(c)
            else:
                slots.append(p)   # its card is made by _step
        while self.list.count():
            take_out(self.list)
        for c in old.values():   # packs no longer on offer (or changed)
            c.hide()
            c.deleteLater()
        self._slots = slots
        for c in self.cards:
            self.list.addWidget(c)
        self._fill_chips(found)
        self._make_next()   # the first new card at once: the page never opens empty
        self._apply_filter()
        self._stepper.start(STEP_GAP_MS)
        self._preload(found)

    @property
    def cards(self) -> list[PackCard]:
        """The packs' cards made so far, in order."""
        return [s for s in self._slots if isinstance(s, PackCard)]

    def card_for(self, pack_id: str) -> PackCard | None:
        return next((c for c in self.cards if c.pack.id == pack_id), None)

    def _step(self):
        """One piece of filling the page: the next pack's card, else one preview pad;
        then a rest (STEP_GAP_MS) for the audio threads before the next one."""
        if self._closed:
            return
        if not self._make_next():
            while self._fills:
                dlg, found, i = self._fills.popleft()
                if dlg is self.preview:   # not closed meanwhile
                    dlg.show_sample(found, i)
                    break
        if self._fills or any(not isinstance(s, PackCard) for s in self._slots):
            self._stepper.start(STEP_GAP_MS)

    def _make_next(self) -> bool:
        """Make the first pack's card still to be made, in its place; False: none left."""
        i = next((i for i, s in enumerate(self._slots) if not isinstance(s, PackCard)), -1)
        if i < 0:
            return False
        p = self._slots[i]
        assert isinstance(p, packs.Pack)
        c = PackCard(p)
        c.opened.connect(lambda card: self.open_pack(card.pack))
        c.pressed.connect(self.press)
        self._insert(sum(isinstance(s, PackCard) for s in self._slots[:i]), c)
        self._slots[i] = c
        if p.id in self._busy:
            busy.set_busy(c.btn, True)
            c.btn.setText(self._shown_pct.get(p.id, "…"))
        c.setVisible(self._shows(p))
        return True

    def _insert(self, at: int, w: QWidget):
        """`w` into the grid at `at` (CardGrid only appends: the rest go after it)."""
        rest = []
        while self.list.count() > at:
            rest.append(self.list.takeAt(at))
        self.list.addWidget(w)
        for item in rest:
            self.list.addItem(item)

    # ------------------------------------------------------------------ filtering
    def _fill_chips(self, found: list[packs.Pack]):
        """All, each kind of pack (most packs first), On my board."""
        tags: dict[str, int] = {}
        for p in found:
            for t in p.tags:
                tags[t] = tags.get(t, 0) + 1
        keys = [ALL, *sorted(tags, key=lambda t: (-tags[t], t.casefold())), MINE]
        if keys == list(self.chip_btns):
            return
        for b in self.chip_btns.values():
            self.chip_group.removeButton(b)
            self.chips.removeWidget(b)
            b.hide()
            b.deleteLater()
        self.chip_btns = {}
        for k in keys:
            # "TV & movies": a lone & is a shortcut marker in a button's text
            b = QPushButton(_("All") if k == ALL else _("On my board") if k == MINE
                            else k.replace("&", "&&"))
            b.setObjectName("filterchip")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=k: self.set_filter(k))
            self.chip_group.addButton(b)
            self.chips.addWidget(b)
            self.chip_btns[k] = b
        if self._filter not in self.chip_btns:
            self._filter = ALL
        self.chip_btns[self._filter].setChecked(True)
        self.chips.invalidate()

    def set_filter(self, key: str):
        self._filter = key if key in self.chip_btns else ALL
        self.chip_btns[self._filter].setChecked(True)
        self._apply_filter()

    def clear_filter(self):
        self.search.clear()
        self.set_filter(ALL)

    def _words(self) -> list[str]:
        return self.search.text().casefold().split()

    def _shows(self, p: packs.Pack) -> bool:
        if self._filter == MINE and add_state(p)[0] == NEW:
            return False
        if self._filter not in (ALL, MINE) and self._filter not in p.tags:
            return False
        return matches(p, self._words())

    def shown(self) -> list[packs.Pack]:
        """The packs the search and chip leave, made or not."""
        return [s.pack if isinstance(s, PackCard) else s for s in self._slots
                if self._shows(s.pack if isinstance(s, PackCard) else s)]

    def _apply_filter(self):
        for c in self.cards:
            c.setVisible(self._shows(c.pack))
        any_shown = bool(self.shown())
        if not any_shown:
            q = self.search.text().strip()
            self.empty_title.setText(_("No packs match “{text}”", text=q) if q
                                     else _("No packs here yet"))
        self.views.setCurrentIndex(0 if any_shown else 1)

    # ------------------------------------------------------------------ the preview
    def open_pack(self, p: packs.Pack):
        """A pack's preview, over the page (a card's Preview, or the card itself)."""
        self.close_pack()
        dlg = PreviewDialog(p, self._play is not None, self)
        self.preview = dlg
        if p.id in self._busy:
            busy.set_busy(dlg.btn, True)
            dlg.btn.setText(self._busy[p.id])
        dlg.btn.clicked.connect(lambda: self.press(p))
        for b in dlg.samples:
            b.clicked.connect(lambda on, b=b: self.hear(b, on))
        dlg.finished.connect(lambda _r, d=dlg: self._preview_closed(d))
        dlg.open()
        if self._play is not None and has_preview(p):
            key = sample_key(p)
            if key in self._samples:
                self._fill(dlg, self._samples[key])
            elif key not in self._sampling:
                self._fetch_samples(p)

    def close_pack(self):
        if self.preview is not None:
            self.preview.reject()

    def _preview_closed(self, dlg: PreviewDialog):
        if self.preview is dlg:
            self.preview = None
            self._stop()
        self._fills = deque(f for f in self._fills if f[0] is not dlg)
        dlg.deleteLater()

    def _fill(self, dlg: PreviewDialog, found: list | None):
        """Its samples onto the preview's pads, a pad a step (_step)."""
        for i in range(len(dlg.samples) if found else 1):
            self._fills.append((dlg, found, i))
        if not self._stepper.isActive():
            self._stepper.start(STEP_GAP_MS)

    # ------------------------------------------------------------------ samples
    def _preload(self, found: list[packs.Pack]):
        """Every pack's samples fetched in the background, one pack at a time, as soon
        as the page is up: a preview then opens with its pads ready, not loading. Each
        is fetched once ever (kept on disk), and a failure just waits for the preview."""
        if self._play is None:
            return
        self._preloads = deque(p for p in found if has_preview(p)
                               and sample_key(p) not in self._samples)
        if self._preload_key is None:
            self._preload_next()

    def _preload_next(self):
        self._preload_key = None
        while self._preloads and not self._closed:
            p = self._preloads.popleft()
            key = sample_key(p)
            if key not in self._samples and key not in self._sampling:
                self._preload_key = key
                self._fetch_samples(p)
                return

    def _fetch_samples(self, p: packs.Pack):
        """A pack's samples, fetched once (kept on disk: asking again is free)."""
        key = sample_key(p)
        self._sampling.add(key)

        def run():
            try:
                found = packs.samples(p, lambda: self._closed)
            except Exception as e:  # noqa: BLE001 - offline, switched off, a bad file
                log.info("no samples for pack %s: %s", p.id, e)
                found = None
            busy.emit(self._sampled, key, found)
        threading.Thread(target=run, daemon=True, name="pack-samples").start()

    def _on_sampled(self, key, found):
        """A pack's samples arrived: onto its preview now, if it's open."""
        self._sampling.discard(key)
        self._samples[key] = found or None
        if self._closed:
            return
        dlg = self.preview
        if dlg is not None and sample_key(dlg.pack) == key:
            self._fill(dlg, found)
        if key == self._preload_key:   # the next pack's, now this one's are in
            self._preload_next()

    def hear(self, b: SampleButton, on: bool):
        """A sample pressed: play it (decoded off the UI thread), or stop it."""
        if self._playing is not None and self._playing is not b:
            self._stop()
        self._serial += 1
        self._ends.stop()
        if not on or b.sample is None or self._play is None:
            self._stop()
            return
        self._playing = b
        smp, serial = b.sample, self._serial

        def run():
            try:
                data = library.decode(str(smp.audio))
                busy.emit(self._decoded, b, data, library.level_gain(data), serial)
            except Exception:  # noqa: BLE001 - a file gone or unreadable: no sound, no crash
                log.warning("couldn't decode pack sample %s", smp.audio, exc_info=True)
                busy.emit(self._decoded, b, None, 1.0, serial)
        threading.Thread(target=run, daemon=True, name="pack-sample").start()

    def _on_decoded(self, b: SampleButton, data, gain: float, serial: int):
        if self._closed or serial != self._serial or self._play is None:
            return   # closed, or another sample (or stop) pressed meanwhile
        if data is None or not self._play(data, gain):
            self._stop()
            if data is not None:
                msg = _("Pick your headphones in Settings → Audio to hear the samples.")
                self._say(msg)
                if self.preview is not None:
                    busy.toast(self.preview, html.escape(msg), "warn")
            return
        self._ends.start(int(len(data) / SR * 1000) + 150)

    def _stop(self):
        """Stop the sample playing, and un-light its button."""
        b, self._playing = self._playing, None
        self._ends.stop()
        if b is None:
            return
        try:
            b.setChecked(False)
        except RuntimeError:   # its preview was closed meanwhile
            pass
        if self._play is not None:
            self._play(None, 1.0)

    # ------------------------------------------------------------------ adding
    def _buttons(self, pack_id: str) -> list[QPushButton]:
        """The Add buttons of a pack: its card's, and its preview's while it's open."""
        out = [c.btn for c in self.cards if c.pack.id == pack_id]
        if self.preview is not None and self.preview.pack.id == pack_id:
            out.append(self.preview.btn)
        return out

    def press(self, p: packs.Pack):
        """A pack's button pressed: Add, or (it's on the board) Remove."""
        if p.id in self._busy or time.monotonic() < self._press_after.get(p.id, 0.0):
            return
        if add_state(p)[0] != ADDED:
            self.add(p)
        elif self._jobs.board is not None:
            self._jobs.board.pack_remove(p)

    def refresh(self):
        """What's on the board changed (a pack removed, or that undone): the buttons follow."""
        if self._closed:
            return
        for c in self.cards:
            if c.pack.id not in self._busy:
                c.show_idle()
        if self.preview is not None and self.preview.pack.id not in self._busy:
            show_add(self.preview.btn, self.preview.pack)
        if self._filter == MINE:
            self._apply_filter()

    def add(self, p: packs.Pack | PackCard):
        if isinstance(p, PackCard):
            p = p.pack
        if p.id in self._busy:
            return
        state = add_state(p)[0]
        if state == ADDED:   # on the board: never a second copy, Remove comes first
            return
        if not net.allowed(packs.FEATURE) and (state == RETRY or not p.downloaded()):
            why = net.off_message(packs.FEATURE)
            self._say(why)
            # the note above may already say it: the press itself gets an answer too
            busy.toast(self.preview or self, html.escape(why), "error")
            return
        win = self.window()   # (the main window; a page on its own has none)
        if self._jobs.board is not None:
            self._jobs.board.pack_adding(p)
        self._jobs.start(p, self._add, self._try_later, None if win is self else win,
                         self._add_some)
        self.bun.set_act(bunacts.RUN)   # running with it till it lands
        for b in self._buttons(p.id):
            busy.set_busy(b, True)
        self._show_progress(p.id)

    def _on_progress(self, pack_id: str):
        if not self._closed and pack_id in self._busy:
            self._show_progress(pack_id)

    def _show_progress(self, pack_id: str):
        """A download's progress on its Add buttons: the preview's in words, a card's
        (half a card wide) just the number."""
        for b in self._buttons(pack_id):
            try:
                b.setText(self._busy[pack_id] if b.property("wide")
                          else self._shown_pct.get(pack_id, "…"))
            except RuntimeError:   # its card was remade meanwhile
                pass

    def _on_ended(self, p: packs.Pack, path):
        """A download landed (Downloads says how it went, then adds it)."""
        if self._closed:
            return
        if not self._busy:
            self.bun.set_act(bunacts.PAT)
        for b in self._buttons(p.id):
            busy.set_busy(b, False)
        self.refresh()
        if path is not None:
            self._say("")
            self.close_pack()   # added: the board's own import reports it from here

    def _on_added(self, p: packs.Pack):
        if self._closed:
            return
        self._press_after[p.id] = time.monotonic() + PRESS_REST_S
        self.bun.play(bunacts.OPEN)
        if add_state(p)[0] != ADDED:   # only some of it came: its button says so
            return
        for b in self._buttons(p.id):
            busy.flash(b, _("✓ Added"))
        if self._filter == MINE:
            self._apply_filter()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape and self.preview is not None:
            self.close_pack()
            return
        super().keyPressEvent(e)

    def done(self, r: int):
        self.close_pack()
        self._stop()
        self._stepper.stop()
        self._closed = True   # (a download still going goes on: Downloads)
        if self._jobs.page is self:
            self._jobs.page = None
        fw = QApplication.focusWidget()
        if fw is not None and self.isAncestorOf(fw):
            # let go of it first: hiding the page passes it on as a Tab press does, to
            # the first rail tab, which then shows the keyboard's ring
            self.had_focus = True
            fw.clearFocus()
        super().done(r)
