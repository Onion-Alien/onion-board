"""Part of the download card (downloadbar.py `DownloadBar`): where it sits and how it
folds: the banner or the corner card over the page (above the player bar and anything low on
the page), folding to its pill and gliding between the two."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, QVariantAnimation
from PySide6.QtGui import QRegion
from PySide6.QtWidgets import QFrame, QWidget

from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.layout import responsive
from soundboard.features.downloads.downloadbits import (CARD_GAP, CARD_MARGIN, CARD_R, CARD_W,
                                                       HEAD_BAR_W, PILL_BAR_W, PILL_R)
from soundboard.features.downloads.downloadmotion import Ghost, mix, moves, part

if TYPE_CHECKING:
    from typing import Any

    _Base = QFrame
else:
    _Base = object


class DownloadPlace(_Base):
    if TYPE_CHECKING:   # what DownloadBar has that these use
        _area: Any
        _collapsed: Any
        _corner: Any
        _fit_tight: Any
        _ghost: Any
        _glide: Any
        _glide_from: Any
        _glide_to: Any
        _host: Any
        _mini: Any
        _outer: Any
        _place_due: Any
        _room: Any
        _sync_head: Any
        _fade_head: Any
        _film: Any
        _fold: Any
        _fold_from: Any
        _fold_to: Any
        _list_size: Any
        _radius: Any
        _spot: Any
        _veil: Any
        _tight: Any
        _under: Any
        btn_min: Any
        contentsMargins: Any
        geometry: Any
        hasHeightForWidth: Any
        heightForWidth: Any
        hide: Any
        isRightToLeft: Any
        isVisible: Any
        isVisibleTo: Any
        panel: Any
        placed: Any
        property: Any
        raise_: Any
        rect: Any
        room_changed: Any
        rows: Any
        s_bar: Any
        scroll_area: Any
        setGeometry: Any
        setParent: Any
        setProperty: Any
        sizeHint: Any
        summary: Any

    def set_collapsed(self, on: bool):
        """Minimised: just the summary line (and a thin bar), in the corner a pill, so the
        page under it shows again; its chevron, or a click anywhere on it, opens it
        again."""
        self._collapsed = on and not self._mini
        if self._corner and self.isVisible():
            self.place()   # at once: no frame of the new view in the old size
        else:
            self._apply_fold()
        self.room_changed.emit()

    def _folded(self) -> bool:
        """Only the summary line shows: minimised, or the window has no room for more."""
        return self._collapsed or self._room == "line"

    def _apply_fold(self):
        folded = self._folded()
        pill = self._corner and folded
        self.setProperty("pill", pill)
        self._fold = 0.0 if folded else 1.0
        self._radius = PILL_R if pill else CARD_R
        self.s_bar.setMaximumWidth(PILL_BAR_W if pill else HEAD_BAR_W)
        self.panel.setVisible(not folded)
        self.scroll_area.setVisible(self.rows.count() > 1 and self._room == "open")
        self._outer.setContentsMargins(8, 6 if folded else 8, 8, 6 if folded else 8)
        self._fold_icon()
        self._sync_head()
        # the window's fitter measures again straight away: without this the box around
        # the bar kept the open list's height, nothing seemed to fit, and a failed link
        # sent a roomy window into the mini player (where the bar never re-measures)
        responsive.touch(self.panel)

    def _set_room(self, room: str):
        if room != self._room:
            self._room = room
            self._apply_fold()

    def _fold_icon(self):
        self.btn_min.setAccessibleName(_("Show more") if self._folded() else _("Hide"))
        # the corner card folds down into its pill and opens upwards; the mini
        # player's bar the other way round
        opens, folds = ("fold_up", "fold_open") if self._corner else ("fold_open", "fold_up")
        icons.set_icon(self.btn_min, opens if self._folded() else folds, "muted")

    def float_in(self, host: QWidget, area: QWidget, under: tuple[QWidget, ...] = ()):
        """A card over the bottom-right corner of `area` (the page; bottom-left right to
        left), above it rather than in its layout, so nothing under it moves when it
        comes and goes. A child of `host`, which holds the page and what's under it:
        it's hidden with it (the mini player). It stands on the highest of `under` that
        shows and has something under it (the Now playing row's chips, the player bar),
        else on the host's bottom; its top never goes past the page's."""
        self._corner = True
        self._ghost = Ghost(self, host)
        self._host = host
        self._area = area
        self._under = under
        self.setParent(host)
        for w in (host, area, *under):
            w.installEventFilter(self)
        self.room_changed.connect(self._place_soon)
        self._tight = True   # makes _fit_tight apply the card's own rule
        self._fit_tight()
        self._fold_icon()
        self.hide()

    # (LayoutRequest: chips came or went on the Now playing row)
    _MOVES = (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show, QEvent.Type.Hide,
              QEvent.Type.LayoutRequest)

    def eventFilter(self, obj, ev):
        if (ev.type() in self._MOVES and self._host is not None
                and (obj is self._host or obj is self._area or obj in self._under)
                and self.isVisibleTo(self._host)
                # (its own frames ask for layouts too: it looks again when it has landed)
                and not (ev.type() == QEvent.Type.LayoutRequest and self._gliding())):
            self._place_soon()
        return False

    def _in_host(self, w: QWidget) -> QRect:
        """`w`'s rectangle in the host's coordinates."""
        host = self._host
        assert host is not None
        win = host.window()
        return QRect(w.mapTo(win, QPoint(0, 0)) - host.mapTo(win, QPoint(0, 0)), w.size())

    def _floor(self, left: int, right: int) -> int:
        """The host y the card stands on, given its host x span: above the highest of
        `under` that shows and has something under it. The Now playing row's chips sit
        on the left: past them the card goes down onto the player."""
        host = self._host
        if host is None:
            return 0
        floor = host.height()
        for w in self._under:
            if not w.isVisibleTo(host) or w.height() <= 0:
                continue
            r = self._in_host(w)
            used = w.childrenRect()   # what's drawn on it (a row's chips), else all of it
            if not used.isEmpty():
                x0, x1 = r.x() + used.left(), r.x() + used.right()
                if x1 < left - CARD_GAP or x0 > right + CARD_GAP:
                    continue   # nothing under the card
            floor = min(floor, r.y())
        return floor

    def _place_soon(self):
        if self._corner:
            self._place_due.start(0)

    def place_now(self):
        """In its corner before the window is painted again: called once the window has
        been laid out for a new size (FitControl._refit). The queued place came only
        after the paint, frames later with a big board: maximised, the card stood at its
        old spot in the middle of the page; restored, outside the window (gone)."""
        if self._corner and self._host is not None and self.isVisibleTo(self._host):
            self._place_due.stop()
            self.place()

    def card_width(self) -> int:
        area = self._area
        return max(200, min(CARD_W, area.width() - 2 * CARD_MARGIN)) if area else CARD_W

    def _card_x(self, w: int) -> int:
        page = self._in_host(self._area) if self._area is not None else QRect()
        return (page.left() + CARD_MARGIN if self.isRightToLeft()
                else page.right() + 1 - w - CARD_MARGIN)

    def place(self):
        """Its size and spot in the corner: the whole list if the page has the height,
        else the running row, else the summary line; minimised, a pill as wide as the
        summary line needs. When it's the card that changed (folded, a row more, other
        words on the pill) it glides there; when the window did, it's there at once."""
        host, area = self._host, self._area
        if host is None or area is None or not self._corner:
            return
        was, fold = self.geometry(), self._fold
        list_was = self.panel.size() if fold > 0 else None
        gliding = self._gliding()
        if gliding:   # measured as it'll end up
            self._outer.setEnabled(True)
        if gliding or self._fold != (0.0 if self._folded() else 1.0):
            self._apply_fold()   # (not every time: it asks for another layout, and place)
        full = w = self.card_width()
        x = self._card_x(w)
        floor = self._floor(x, x + w)
        room_h = floor - self._in_host(area).top() - 2 * CARD_GAP
        lay = self._outer
        h = 0
        for room in ("open", "row", "line"):
            self._set_room(room)
            lay.activate()
            h = self.heightForWidth(w) if self.hasHeightForWidth() else self.sizeHint().height()
            if h <= room_h:
                break
        if self._collapsed:   # the pill: as wide as its line, never wider than the card
            w = min(w, self.summary.sizeHint().width() + 20)
        h = max(0, min(h, room_h))
        x = self._card_x(w)
        to = QRect(x, floor - h - CARD_GAP, w, h)
        spot = (self._card_x(full), full, floor, room_h)
        moved, self._spot = spot != self._spot, spot
        end = self._fold
        # (on its way in: it comes at the size it'll have, its first words only measured now)
        coming = self._ghost is not None and self._ghost.coming and fold == end
        if (moved or coming or not moves() or not self.isVisible()
                or (was == to and fold == end)):
            self._glide.stop()
            self._loose()
            if self.geometry() != to:
                self.setGeometry(to)
            lay.activate()
            self._fit_tight()
            self._film.setGeometry(self.panel.geometry())
            self.raise_()
            self.placed.emit()
            return
        if gliding and to == self._glide_to and end == self._fold_to:
            going = self._glide.currentTime()   # on its way there already: it goes on
        else:
            going = 0
            self._glide.stop()
            self._glide_from, self._glide_to = was, to
            self._fold_from, self._fold_to = fold, end
        # the list at its full size for the whole way, its edge cutting it off: the rows
        # never squash together
        margin = 2 * (8 + 1)
        head = self.summary.sizeHint().height()
        if end > 0:
            size = QSize(full - margin, h - margin - head - lay.spacing())
        else:
            size = list_was or self.panel.size()
        self._list_size = size
        self.panel.setVisible(fold > 0 or end > 0)
        lay.setEnabled(False)
        # the pictures as for the wider end: they don't drop out as it slides
        self._fit_tight(full)
        if not going:
            self._glide.start()
        self._glide_step(self._glide.currentValue() if going else 0.0)

    def _gliding(self) -> bool:
        return self._glide.state() == QVariantAnimation.State.Running

    def _glide_step(self, k: float):
        """One frame of a glide: the card's corner stays put, its two free edges move as
        one, and the list under the summary line closes (or opens) with them."""
        a, b = self._glide_from, self._glide_to
        r = QRect(QPoint(round(mix(a.left(), b.left(), k)), round(mix(a.top(), b.top(), k))),
                  QPoint(round(mix(a.right(), b.right(), k)),
                         round(mix(a.bottom(), b.bottom(), k))))
        fold = self._fold = mix(self._fold_from, self._fold_to, k)
        self._radius = mix(PILL_R, CARD_R, fold)
        self.setGeometry(r)
        head = self.summary.sizeHint().height()
        top = 1 + round(mix(6, 8, fold))
        self.s_bar.setMaximumWidth(round(mix(PILL_BAR_W, HEAD_BAR_W, fold)))
        self.summary.setGeometry(9, top, r.width() - 18, head)
        below = top + head + self._outer.spacing()
        size = self._list_size
        x = 9 if self.isRightToLeft() else r.width() - 9 - size.width()
        at = QRect(QPoint(x, below), size)
        self.panel.setGeometry(at)
        # (a shorter list: the rows still gliding up from further down show too)
        self._film.setGeometry(at.united(QRect(at.x(), below, 1, max(1, r.height() - below))))
        # only inside the card's margins: never past its border or its round corners
        inside = QRect(9, below, r.width() - 18, r.height() - 9 - below)
        for w in (self.panel, self._film):
            sight = w.geometry().intersected(inside)
            w.setMask(QRegion(sight.translated(-w.pos())) if not sight.isEmpty()
                      else QRegion(-2, -2, 1, 1))
        self._fade_head()
        self._veil.pose(at.intersected(self.rect()), 1 - part(fold, 0.25, 0.9))
        self.raise_()
        self.placed.emit()   # the toasts standing on it go with it

    def _loose(self):
        """Not gliding any more: the layout places the list again, all of it in sight."""
        self._veil.hide()
        self.panel.clearMask()
        self._film.clearMask()
        self._outer.setEnabled(True)

    def _end_glide(self):
        """Stopped where it is (the card went)."""
        self._film.end()
        self._glide.stop()
        self._loose()
        self._apply_fold()

    def _glide_done(self):
        self._loose()
        self._apply_fold()
        self._fit_tight()
        self.place()
