"""The waveform in the trim control (trim.py): the sound's peaks with a start and an end
handle to drag. The big one (Edit sound's Advanced view, `set_big`) adds a time ruler, zoom,
the volume line (an automation clip's: see volumeline), and splices: numbered parts made
from a dragged range that can be joined to play back to back (soundfx.join). Its time ruler
is a seek bar (a click or a drag moves the playing sound there) and the playhead can be
dragged along too; a click on the wave itself only selects (a splice, or the whole sound),
it never moves the playhead."""
from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFontMetricsF, QPainter, QPen, QRegion
from PySide6.QtWidgets import QMenu, QToolTip, QWidget

from engine.dsp import soundfx, volumeline
from soundboard.core.community import achievements
from soundboard.core.reports import usage
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.visuals import icons
from soundboard.i18n import _
from soundboard.ui.kit.visuals.pixels import snap_to_pixels

HANDLE_PX = 8   # how close to a handle a press grabs it
PLAY_PX = 14    # ...and to the playhead: it moves while the pointer aims at it
PLAY_DRAG_PX = 4   # the big one's playhead: moved this far it's a drag, less is a click
BIG_H = 110     # the big waveform's least height (Advanced): on a short screen it gives
                # the columns under it room (they scroll); taller, it takes its share
RULER_H = 20    # its time ruler
TAG_H = 18      # a cut removal tag's pill height
TAG_LANE_H = 24  # dedicated lane above the wave while cut tags are shown
TAG_ICON = 11   # painted icon inside a cut removal tag
TAG_PAD = 6     # left/right padding inside a cut removal tag
TAG_ICON_GAP = 4  # gap between the icon and label inside a cut removal tag
TAG_GAP = 4     # least gap between adjacent cut removal tags
TAG_HIT_PAD = 3  # extra vertical click padding around a tag pill (>= 24 px target)
MAX_ZOOM = 16   # the big one zooms in to a sixteenth of the sound
COL_PX = 2      # the big one draws a bar every 2 px
BADGE_H = 18    # a splice's number badge
LEVEL_TOP = 8   # full volume on the level line: this far under the ruler
POINT_R = 5     # a level point's radius
POINT_GRAB = 10  # how near a press must be to grab one
LINE_GRAB = 6   # ...and to the line: a press there puts a point there
BEND_PX = 120   # a bend circle dragged this far up or down: a full curve
BEND_R = 3.5    # a bend circle's radius
BEND_GRAB = 7   # ...and how near a press must be to grab it (nearer the line: a new point)
KNOB_H = 22     # a trim handle's grip, at the bottom (the volume line's ends are above)
MENU_PX = 4     # a right press that moves less than this is a click (the menu), not a drag
# ruler steps (seconds): the first that leaves room between its labels
STEPS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600)


def ruler_text(t: float, step: float) -> str:
    """0:03 for whole-second steps, 0:03.5 / 0:03.25 for finer ones."""
    m, s = divmod(max(t, 0.0) + 1e-9, 60)
    if step >= 1:
        return f"{int(m)}:{int(s):02d}"
    places = 1 if round(step * 10, 6) == int(round(step * 10, 6)) else 2
    return f"{int(m)}:{s:0{3 + places}.{places}f}"


def line_tip() -> str:
    """How the volume line works (the waveform's tooltip, and the hint under it)."""
    return _("Click the line to add a point. Right-click a point to remove it.")


def put_back_tip() -> str:
    return _("Cut out. Click to put this part back.")


def cut_tag_text(seconds: float) -> str:
    """Short label on a compacted cut removal tag (e.g. '−2.0 s' or '−1:20.0')."""
    seconds = max(seconds, 0.0)
    if seconds >= 60.0:
        return f"\u2212{soundfx.fmt_s(seconds)}"
    if seconds < 0.1:
        return f"\u2212{seconds:.2f} s"
    return f"\u2212{seconds:.1f} s"


def cut_tag_tip(a: float, b: float) -> str:
    return _("Cut out {start} to {end} ({length}). Click to restore or delete from file.",
             start=soundfx.fmt_s(a), end=soundfx.fmt_s(b), length=soundfx.fmt_s(b - a))


def splice_tip(title: str, a: float, b: float) -> str:
    return _("{name}: {start} to {end}", name=title, start=soundfx.fmt_s(a),
             end=soundfx.fmt_s(b))


class Waveform(QWidget):
    """Peaks with two handles. `moved(start, end)` in seconds (end = length for 'the
    end') while a handle is dragged. The big one also has splices: `spliced()` when
    one is made, moved or removed, or its fades dragged; and `scrubbed(t, done)` while
    its ruler or playhead is dragged to `t` seconds (`done` on letting go). A click on a
    splice picks it (`picked(i)`, None: none), a right-click asks for its menu
    (`menu_asked(i, global pos)`). Each splice has a level line over its waveform, its
    points dragged for its fades and volume (in `parts`, `level_moved(i)`); the sound
    has one too (`lined(line, fade_in, fade_out)`, SoundMeta.volume_line). Like an
    automation clip's: a press on the line puts a point there, points drag anywhere
    between their neighbours (the ends up and down), the circle halfway along a slope
    curves it, a right-click on a point takes it out."""
    moved = Signal(float, float)
    range_changed = Signal()
    spliced = Signal()
    scrubbed = Signal(float, bool)
    picked = Signal(object)
    menu_asked = Signal(int, QPoint)
    gap_menu_asked = Signal(int, QPoint)   # a compacted cut removal tag clicked: (gap key, pos)
    lined = Signal(list, float, float)   # the sound's volume line, and the fades it makes
    level_moved = Signal(int)   # a splice's level line dragged (its volume may have changed)
    refused = Signal()          # locked, and a press here would have changed something

    def __init__(self, peaks: np.ndarray | Sequence[float], length: float):
        super().__init__()
        self.peaks = peaks
        self.length = max(length, 0.001)
        self.start, self.end = 0.0, self.length
        self.play: float | None = None   # where it's playing now (seconds), None: it isn't
        # a handle, (splice, side), "range" for a draft, or "play" to seek
        self._drag: str | tuple[int, int] | None = None
        self._grab: tuple[float, float] | None = None   # (x, view start): dragging it along
        self.big = False
        self.fine: np.ndarray | None = None   # more peaks, for the big one (set_fine)
        self.view = (0.0, self.length)        # the part the big one shows (zoom)
        self._zoom_counted = False            # zoomed in or out yet (counted once)
        self.fades = (0.0, 0.0)               # fade in / out (s): the line, when it has none
        self.line: list[list[float]] = []     # the sound's volume line (SoundMeta.volume_line)
        self._bend0: tuple[float, float] | None = None   # a bend's press: (y, its curve)
        self._ghost: QPointF | None = None    # where a press would put a point
        self._menu: QMenu | None = None       # a point's right-click menu
        self._rpoint: tuple | None = None     # (line, point, where): right-pressed on it
        self.splices: list[list[float]] = []  # [[start, end], ...] in seconds, made in order
        self.parts: list[dict] = []           # each one's own settings (soundfx "parts")
        self.names: list[str] = []            # what each is called ("": just its number)
        self.locked = False                   # nothing here changes (Edit sound's Lock)
        self.selected: int | None = None      # the splice picked: the panels edit it
        self._rpress: QPointF | None = None   # a right press, until it's a click or a drag
        self._play_press: QPointF | None = None   # ...on the big one's playhead (not yet a drag)
        self.joined = False                   # they play back to back (not the handles)
        self.selection: tuple[float, float] | None = None
        self._anchor = 0.0
        self._hover: int | None = None        # the splice under the pointer
        self._gap_hover: int | None = None    # a grey part under it (_gap_at's key)
        self._tag_hover: int | None = None    # a compacted cut tag under it (_gap_at's key)
        self._tag_open: int | None = None     # cut tag whose menu is currently open
        self._tag_press: int | None = None    # press started on this cut tag
        self._edge_spans: list[list[float]] | None = None   # frozen map while dragging handle
        self._click: int | None = None        # a press in that gap: a click puts it back
        self.setMinimumHeight(70)
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setMouseTracking(True)   # (the pointer over the handles and playhead)
        self.setToolTip(_("Drag the handles to cut off the start and end. Only the part "
                          "between them plays.") + " " + line_tip())

    def set_peaks(self, peaks: np.ndarray | Sequence[float]):
        self.peaks = peaks
        self.update()

    def set_range(self, start: float, end: float):
        self.start, self.end = start, end
        self.update()

    def set_play(self, t: float | None):
        if self._drag == "play":
            return   # it's being dragged: where the pointer is, not where it plays
        t = None if t is None else min(max(t, 0.0), self.length)
        if t != self.play:
            self.play = t
            self.update()

    def set_big(self, on: bool):
        """Advanced's big waveform (ruler, zoom, fades) or the tab's small one."""
        self.big = on
        if not on:
            self.clear_range()
            self.pick(None)   # (Simple has no panels of a splice's own)
        self._sync_view(was_compacted=self._compacted(), was_zoomed=False)
        self.setToolTip(_("Drag the handles to cut off the start and end. Click or drag "
                          "the time ruler, or drag the playhead, to move where it plays. "
                          "Ctrl+scroll zooms. Drag with the right mouse button, or "
                          "Shift+scroll, to move along.") + " " +
                        _("Scroll to zoom. Click a splice for effects of its own, "
                          "right-click it for more.") + " " + line_tip()
                        if on else
                        _("Drag the handles to cut off the start and end. Only the part "
                          "between them plays.") + " " + line_tip())
        self.update()

    def set_fine(self, peaks: np.ndarray | None):
        """Peaks enough to zoom into (the big one draws these when it has them)."""
        self.fine = None if peaks is None or not len(peaks) else np.asarray(peaks, np.float32)
        self.update()

    def clear_range(self):
        if self._drag == "range":
            self._drag = None
        if self.selection is not None:
            self.selection = None
            self.range_changed.emit()
            self.update()

    def _select_to(self, x: float):
        t = self._t(x)
        a, b = sorted((self._anchor, t))
        if b - a < soundfx.MIN_TRIM_S * 2 or abs(x - self._x(self._anchor)) < PLAY_DRAG_PX:
            span = None
        else:
            span = (round(a, 3), round(b, 3))
        if self.selection != span:
            self.selection = span
            self.range_changed.emit()
            self.update()

    def make_splice(self):
        if (not self.big or self.selection is None or self.locked
                or len(self.splices) >= soundfx.MAX_SPLICES):
            return
        self.splices.append(list(self.selection))
        self.parts.append({})
        self.names.append("")
        self.clear_range()
        usage.used("edit-splice-marked")
        self.spliced.emit()
        self.setFocus(Qt.FocusReason.MouseFocusReason)

    def title(self, i: int) -> str:
        """What splice `i` is called: its name, or "Splice 2"."""
        name = self.names[i] if 0 <= i < len(self.names) else ""
        return name or _("Splice {n}", n=i + 1)

    def rename_splice(self, i: int, name: str):
        """Splice `i` called `name` ("", or what it's called without one: just its number)."""
        if self.locked or not 0 <= i < len(self.splices):
            return
        name = " ".join(name.split())[:soundfx.MAX_SPLICE_NAME]
        name = "" if name == _("Splice {n}", n=i + 1) else name
        if name != self.names[i]:
            self.names[i] = name
            self.update()
            self.spliced.emit()

    def cut_result(self) -> tuple[list[list[float]], list[dict]] | None:
        """What Cut out leaves (_cut), without the names."""
        got = self._cut()
        return None if got is None else got[:2]

    def _cut(self) -> tuple[list[list[float]], list[dict], list[str]] | None:
        """The splices, their own settings and their names once the selection is cut out of what
        plays (joined, so the sound plays straight on across the gap); None when that
        changes nothing, leaves nothing or makes too many parts. Splices only marked
        (not joined) stay in the way on the big one, where they show; the small one
        has none to show, so plain ones there just make way."""
        if self.selection is None or self.locked:
            return None
        if self.splices and not self.joined and (self.big or any(self.parts)
                                                 or any(self.names)):
            return None
        a, b = self.selection
        if self.joined:
            spans, parts, called = self.splices, self.parts, self.names
        else:
            spans, parts, called = [[self.start, self.end]], [{}], [""]
        out: list[list[float]] = []
        own: list[dict] = []
        names: list[str] = []
        for (s, e), part, name in zip(spans, parts, called):
            if e <= a or s >= b:   # not in the cut: as it was
                out.append([s, e])
                own.append(dict(part))
                names.append(name)
                continue
            # cut in two: each side keeps the part's own settings, not its volume line
            # (that was drawn over the whole of it)
            keep = {k: v for k, v in part.items() if k not in self.FADE_KEYS or k == "volume"}
            for lo, hi in ((s, a), (b, e)):
                if hi - lo >= soundfx.MIN_TRIM_S:
                    out.append([round(lo, 3), round(hi, 3)])
                    own.append(dict(keep))
                    names.append(name)
        if not out or len(out) > soundfx.MAX_SPLICES or out == [list(sp) for sp in spans]:
            return None
        return out, own, names

    def cut_out(self):
        """The selection taken out of what plays: what's left plays back to back."""
        got = self._cut()
        if got is None:
            return
        was_compacted = self._compacted()
        was_zoomed = self.zoomed()
        self.splices, self.parts, self.names = got
        self.joined = True
        self._hover = self._gap_hover = self._tag_hover = None
        achievements.bump("cut_out")
        usage.used("edit-cut-out")
        if getattr(self, "_put_back", False):   # a cut put back, then cut again
            achievements.at_least("recut", 1)
        if self.selected is not None:
            self.pick(None, True)
        self.clear_range()
        self._sync_view(was_compacted, was_zoomed)
        self.update()
        self.spliced.emit()
        self.setFocus(Qt.FocusReason.MouseFocusReason)

    def cut_view(self) -> bool:
        """The joined splices are just the sound with parts cut out of it (in order, none
        over another, none with settings or a name of its own): shown compacted with clickable
        removal tags, and it can be cut again anywhere. (A splice's own effects: the
        Splices tab.)"""
        if not self.joined or not self.splices:
            return False
        if any(self.names) or any(self.has_own(i) for i in range(len(self.splices))):
            return False
        return all(a[1] <= b[0] for a, b in zip(self.splices, self.splices[1:]))

    def _compacted(self) -> bool:
        return self.cut_view()

    def _disp_spans(self) -> list[list[float]]:
        if self._edge_spans is not None:
            return self._edge_spans
        return self.splices

    def _kept_spans(self) -> list[tuple[float, float]]:
        if self._compacted():
            return [(a, b) for a, b in self._disp_spans()]
        return [(0.0, self.length)]

    def _view_len(self) -> float:
        if self._compacted():
            return max(sum(b - a for a, b in self._disp_spans()), 0.001)
        return self.length

    def _src_to_disp(self, t: float) -> float:
        if not self._compacted():
            return t
        acc = 0.0
        for a, b in self._disp_spans():
            if t <= a:
                return acc
            if t <= b:
                return acc + (t - a)
            acc += b - a
        return acc

    def _disp_to_src(self, d: float) -> float:
        if not self._compacted():
            return min(max(d, 0.0), self.length)
        spans = self._disp_spans()
        if d <= 0.0:
            return spans[0][0]
        acc = 0.0
        for a, b in spans:
            span = b - a
            if d <= acc + span:
                return a + (d - acc)
            acc += span
        return spans[-1][1]

    def _sync_view(self, was_compacted: bool, was_zoomed: bool):
        total = self._view_len()
        if not self.big or not was_zoomed or was_compacted != self._compacted():
            self.view = (0.0, total)
        else:
            span = min(max(self.view[1] - self.view[0], total / MAX_ZOOM), total)
            v0 = min(max(self.view[0], 0.0), total - span)
            self.view = (v0, v0 + span)
        base = BIG_H if self.big else 70
        extra = TAG_LANE_H if self._has_cut_tags() else 0
        self.setMinimumHeight(base + extra)

    def _cut_tag_items(self) -> list[tuple[int, float, tuple[float, float]]]:
        """(gap key, seam source time, (a, b)) for each removed part in order."""
        if not self._compacted():
            return []
        items: list[tuple[int, float, tuple[float, float]]] = []
        span = self._gap_span(self.GAP_START)
        if span is not None:
            items.append((self.GAP_START, self.splices[0][0], span))
        for i in range(len(self.splices) - 1):
            span = self._gap_span(i)
            if span is not None:
                items.append((i, self.splices[i][1], span))
        span = self._gap_span(self.GAP_END)
        if span is not None:
            items.append((self.GAP_END, self.splices[-1][1], span))
        return items

    def _has_cut_tags(self) -> bool:
        return bool(self._cut_tag_items())

    def set_open_tag(self, g: int | None):
        """Keep the tag for gap `g` highlighted while its menu is open."""
        if g != self._tag_open:
            self._tag_open = g
            self.update()

    def _tag_font(self):
        f = self.font()
        f.setPointSizeF(f.pointSizeF() * 0.85)
        return f

    def _cut_tags(self) -> list[tuple[int, float, tuple[float, float], QRectF]]:
        """Visible removal tags as (gap key, seam x, (a, b), pill rect), nudged apart
        so neighbouring pills never overlap."""
        items = self._cut_tag_items()
        if not items:
            return []
        fm = QFontMetricsF(self._tag_font())
        left, width = self._area()
        v0, v1 = self.view if self.big else (0.0, self._view_len())
        lane_top = (RULER_H + 1.0) if self.big else 1.0
        py = lane_top + (TAG_LANE_H - TAG_H) / 2.0
        placed: list[list] = []
        for g, seam_t, span in items:
            sd = self._src_to_disp(seam_t)
            if self.big and not (v0 - 1e-6 <= sd <= v1 + 1e-6):
                continue
            ax = self._x(seam_t)
            text = cut_tag_text(span[1] - span[0])
            w = max(36.0, TAG_PAD + TAG_ICON + TAG_ICON_GAP + fm.horizontalAdvance(text) + TAG_PAD)
            bx = (ax if g == self.GAP_START
                  else ax - w if g == self.GAP_END
                  else ax - w / 2.0)
            hi = max(left, left + width - w)
            bx = min(max(bx, left), hi)
            placed.append([g, ax, span, bx, w, hi])
        for i in range(1, len(placed)):
            prev_end = placed[i - 1][3] + placed[i - 1][4] + TAG_GAP
            if placed[i][3] < prev_end:
                placed[i][3] = prev_end
        if len(placed) > 1:
            last = placed[-1]
            if last[3] > last[5]:
                last[3] = last[5]
                for i in range(len(placed) - 2, -1, -1):
                    limit = placed[i + 1][3] - placed[i][4] - TAG_GAP
                    if placed[i][3] > limit:
                        placed[i][3] = max(left, limit)
        return [(g, ax, span, QRectF(bx, py, w, TAG_H))
                for g, ax, span, bx, w, _hi in placed]

    def _tag_at(self, x: float, y: float) -> tuple[int, QRectF] | None:
        for g, _ax, _span, rect in self._cut_tags():
            if rect.adjusted(-2, -TAG_HIT_PAD, 2, TAG_HIT_PAD).contains(x, y):
                return g, rect
        return None

    def _tag_popup_pos(self, rect: QRectF) -> QPoint:
        return self.mapToGlobal(QPoint(round(rect.left()), round(rect.bottom() + 4)))

    GAP_START, GAP_END = -1, -2   # _gap_at: the grey part before / after what plays

    def _puts_back(self) -> bool:
        """Every grey part can be put back with a click: the cuts (joined, plain), or
        the plain trim's ends while no splices are marked over them."""
        return self.cut_view() or (not self.joined and not self.splices)

    def _gap_span(self, g: int) -> tuple[float, float] | None:
        """Where grey part `g` (_gap_at's key) is, in seconds; None if there's none."""
        if not self._puts_back():
            return None
        lo, hi = self._ends()
        if g == self.GAP_START:
            span = (0.0, lo)
        elif g == self.GAP_END:
            span = (hi, self.length)
        elif self.joined and 0 <= g < len(self.splices) - 1:
            span = (self.splices[g][1], self.splices[g + 1][0])
        else:
            return None
        return span if span[1] - span[0] >= 0.005 else None

    def _gap_at(self, t: float) -> int | None:
        """The grey part `t` is in: i for the cut between splice i and the next one,
        GAP_START / GAP_END for what's cut off before or after (a cut at the very start
        or end is a cut like any other: it's put back the same way). Compacted cuts
        live in their removal tags instead of grey bands."""
        if self._compacted() or not self._puts_back():
            return None
        keys = [self.GAP_START, self.GAP_END]
        if self.joined:
            keys += range(len(self.splices) - 1)
        for g in keys:
            span = self._gap_span(g)
            if span is not None and span[0] < t < span[1]:
                return g
        return None

    def rejoin(self, i: int):
        """Grey part `i` (_gap_at's key) put back: the cut between splice i and the next
        (they play as one again), or the part cut off before or after. Back to one
        part, the sound is plainly trimmed again (its start and end handles)."""
        if self.locked or self._gap_span(i) is None:
            return
        was_compacted = self._compacted()
        was_zoomed = self.zoomed()
        if i in (self.GAP_START, self.GAP_END) and not self.joined:
            if i == self.GAP_START:
                self.start = 0.0
            else:
                self.end = self.length
            self._gap_hover = self._hover = None
            self.update()
            self.moved.emit(self.start, self.end)
            return
        if i == self.GAP_START:
            a, b = 0.0, self.splices[0][1]
            self.splices[0][0] = 0.0
        elif i == self.GAP_END:
            a, b = self.splices[-1][0], self.length
            self.splices[-1][1] = self.length
        else:
            a, b = self.splices[i][0], self.splices[i + 1][1]
            self.splices[i:i + 2] = [[a, b]]
            keep = {k: v for k, v in self.parts[i].items()
                    if k not in self.FADE_KEYS or k == "volume"}
            self.parts[i:i + 2] = [keep]
            self.names[i:i + 2] = [self.names[i]]
        achievements.bump("cut_back")
        usage.used("edit-cut-back")
        self._put_back = True
        self._gap_hover = self._hover = self._tag_hover = self._tag_open = None
        self._edge_spans = None
        if len(self.splices) == 1 and not self.has_own(0):
            self.start, self.end = a, b
            self.splices, self.parts, self.names, self.joined = [], [], [], False
        if self.selected is not None:
            self.pick(None, True)
        self._sync_view(was_compacted, was_zoomed)
        self.update()
        self.spliced.emit()
        if not self.joined:
            self.moved.emit(self.start, self.end)

    def set_splices(self, splices: list[list[float]], joined: bool,
                    parts: list[dict] | None = None, names: list[str] | None = None):
        was_compacted = self._compacted()
        was_zoomed = self.zoomed()
        self._edge_spans = None
        self.clear_range()
        self.splices = [list(sp) for sp in splices]
        got = parts or []
        self.parts = [dict(got[i]) if i < len(got) else {} for i in range(len(self.splices))]
        called = names or []
        self.names = [called[i] if i < len(called) else "" for i in range(len(self.splices))]
        self.joined = joined and bool(self.splices)
        self._hover = self._gap_hover = self._tag_hover = self._tag_open = None
        self._sync_view(was_compacted, was_zoomed)
        self.update()
        self.spliced.emit()
        if self.selected is not None:   # (Undo: the same one if it's still there)
            self.pick(self.selected if self.selected < len(self.splices) else None, True)

    def put_all_back(self):
        """Keep all: the whole sound plays again. Plain cuts go with it (they're only
        the sound with parts taken out); splices with settings or a name of their own stay
        marked, just no longer joined."""
        was_compacted = self._compacted()
        was_zoomed = self.zoomed()
        self._edge_spans = None
        if self.cut_view() or (not self.joined and not any(self.parts)
                               and not any(self.names) and not self.big):
            self.splices, self.parts, self.names = [], [], []
        self.joined = False
        self.start, self.end = 0.0, self.length
        self._hover = self._gap_hover = self._tag_hover = self._tag_open = None
        if self.selected is not None:
            self.pick(None, True)
        self.clear_range()
        self._sync_view(was_compacted, was_zoomed)
        self.update()
        self.spliced.emit()

    def remove_splice(self, i: int):
        if 0 <= i < len(self.splices):
            was_compacted = self._compacted()
            was_zoomed = self.zoomed()
            self._edge_spans = None
            del self.splices[i]
            del self.parts[i]
            del self.names[i]
            self.joined = self.joined and bool(self.splices)
            self._hover = self._tag_hover = self._tag_open = None
            sel = self.selected   # (first: the panels mustn't save into the wrong one)
            if sel is not None and sel >= i:   # it, gone; or a later one, one place on
                self.pick(None if sel == i else sel - 1, True)
            self._sync_view(was_compacted, was_zoomed)
            self.update()
            self.spliced.emit()

    def pick(self, i: int | None, again: bool = False):
        """Splice `i` picked (None: the whole sound): `picked` tells the panels.
        `again`: tell them even when it's the same (its place or settings changed)."""
        if i is not None:
            self.clear_range()
        if i != self.selected or again:
            self.selected = i
            self.update()
            self.picked.emit(i)

    FADE_KEYS = ("fade_in", "fade_out", "fade_in_from", "fade_out_to", "fade_in_to",
                 "fade_out_from", "volume", "line")

    def set_locked(self, on: bool):
        """Edit sound's Lock: it still plays, seeks, zooms and picks splices to look at,
        and nothing on it changes."""
        if on == self.locked:
            return
        self.locked = on
        self._ghost = None
        if on:
            self.clear_range()
            self._drag = self._bend0 = self._tag_press = self._edge_spans = None
            self.set_open_tag(None)
            self._set_gap_hover(None, None)
            self._set_tag_hover(None, None)
        self.update()

    def _would_change(self, x: float, y: float) -> bool:
        """A left press here changes something (or starts to) when it isn't locked."""
        return (self._tag_at(x, y) is not None
                or self._on_knob(x, y) or self._env_at(x, y) is not None
                or self._on_line(x, y) is not None or self._splice_edge(x) is not None
                or self._gap_at(self._t(x)) is not None
                or any(abs(x - self._x(t)) <= HANDLE_PX for t in self._ends()))

    def _press_locked(self, x: float, y: float):
        if self._would_change(x, y):
            self.refused.emit()
        elif self.big:
            if not self.cut_view():
                self.pick(self._splice_at(self._t(x)))
        elif self.play is not None:
            self._scrub(x, True)   # plays from there, as it does unlocked

    def has_own(self, i: int) -> bool:
        """Splice `i` has settings of its own, beyond its volume line (fades, volume)."""
        p = self.parts[i] if 0 <= i < len(self.parts) else {}
        return any(k not in self.FADE_KEYS for k in p)

    def clear_own(self):
        """Every splice back to what it is plain (its volume line stays: that's the line's
        to change, on the waveform)."""
        self.parts = [{k: v for k, v in p.items() if k in self.FADE_KEYS} for p in self.parts]
        self.update()

    def part_fades(self, i: int) -> tuple[float, float]:
        if not 0 <= i < len(self.splices):
            return 0.0, 0.0
        a, b = self.splices[i]
        return volumeline.fades(soundfx.part_line(self.parts[i]), b - a)

    def set_part_fade(self, i: int, key: str, seconds: float):
        """Splice `i`'s "fade_in" or "fade_out" set to `seconds` (0: off): its volume
        line's fade (volumeline.with_fade)."""
        if not 0 <= i < len(self.splices):
            return
        a, b = self.splices[i]
        line = volumeline.with_fade(soundfx.part_line(self.parts[i]), key[5:], seconds, b - a)
        self._set_part_line(i, line)

    def _set_part_line(self, i: int, line: list):
        """Splice `i`'s volume line, and the fades it makes (what older versions read)."""
        a, b = self.splices[i]
        p = {k: v for k, v in self.parts[i].items() if k not in self.FADE_KEYS or k == "volume"}
        if line:
            p["line"] = line
            p["fade_in"], p["fade_out"] = volumeline.fades(line, b - a)
        self.parts[i] = soundfx.clean_part(p)
        self.update()
        self.level_moved.emit(i)
        self.spliced.emit()

    def set_line(self, line: list, fades: tuple[float, float]):
        """The sound's volume line (SoundMeta.volume_line; []: its plain `fades`)."""
        line = [list(pt) for pt in line]
        if (line, tuple(fades)) != (self.line, self.fades):
            self.line, self.fades = line, tuple(fades)
            self.update()

    def _top(self) -> float:
        return ((RULER_H if self.big else 0.0)
                + (TAG_LANE_H if self._has_cut_tags() else 0.0))

    def _level_top_pad(self) -> float:
        return LEVEL_TOP + (6.0 if self._has_cut_tags() else 0.0)

    def _level_y(self, level: float) -> float:
        """Where a level (0 silence .. 1 full volume) is drawn: the middle line up to
        just under the ruler (the top), above the loudest peaks."""
        r = QRectF(self.rect()).adjusted(0.5, 0.5 + self._top(), -0.5, -0.5)
        mid, top = r.center().y(), r.top() + self._level_top_pad()
        return mid - min(max(level, 0.0), 1.0) * (mid - top)

    def _level_of(self, y: float) -> float:
        r = QRectF(self.rect()).adjusted(0.5, 0.5 + self._top(), -0.5, -0.5)
        mid, top = r.center().y(), r.top() + self._level_top_pad()
        span = max(mid - top, 1.0)
        level = min(max((mid - y) / span, 0.0), 1.0)
        # within a pixel of either end is that end: the middle line can sit on a half
        # pixel, and a drag onto it read 0.01, not silence
        if level * span <= 1.0:
            return 0.0
        if (1.0 - level) * span <= 1.0:
            return 1.0
        return level

    def _span(self, i: int) -> tuple[float, float]:
        """Where line `i` runs (seconds): splice `i`, or (-1) the sound's handles."""
        if i < 0:
            return self.start, self.end
        a, b = self.splices[i]
        return a, b

    def _vol(self, i: int) -> float:
        """How loud line `i` is drawn at full (a splice's own volume, up to full)."""
        if i < 0:
            return 1.0
        return min(float(self.parts[i].get("volume", 1.0)), 1.0)

    def _env(self, i: int) -> list[list[float]]:
        """Line `i`'s points [seconds into the sound, level, curve] (i = -1: the
        sound's, between its handles; its fades' when it has none of its own)."""
        a, b = self._span(i)
        if i < 0:
            line = self.line or volumeline.from_fades(*self.fades)
        else:
            line = soundfx.part_line(self.parts[i])
        return [[a + t, lv, c] for t, lv, c in volumeline.points(line, b - a)]

    def _set_env(self, i: int, pts: list[list[float]]):
        """Line `i` dragged to these points (as _env gives them)."""
        a, b = self._span(i)
        line = volumeline.store([[t - a, lv, c] for t, lv, c in pts], b - a)
        if i >= 0:
            self._set_part_line(i, line)
            return
        self.line = line
        self.fades = volumeline.fades(line, b - a) if line else (0.0, 0.0)
        self.update()
        self.lined.emit(line, *self.fades)

    def _env_lines(self) -> list[int]:
        """Which volume lines show: each splice's (on the big one), and the sound's
        while its handles play (joined, the sound plays its splices)."""
        own = list(range(len(self.splices))) if self.big else []
        return own + ([] if self.joined else [-1])

    def _loaded(self) -> bool:
        return self.fine is not None or bool(len(self.peaks))

    def _env_points(self) -> list[tuple[QPointF, tuple]]:
        """(where, what) of every point that can be dragged: ("env", line, k) for its
        points, ("bend", line, k) for the circle halfway along the part after point k
        (where that part slopes)."""
        out: list[tuple[QPointF, tuple]] = []
        if not self._loaded() or self.selection is not None:
            return out
        for i in self._env_lines():
            env, vol = self._env(i), self._vol(i)
            for k, (t, lv, _c) in enumerate(env):
                out.append((QPointF(self._x(t), self._level_y(lv * vol)), ("env", i, k)))
            for k in range(len(env) - 1):
                (ta, la, _c), (tb, lb, _d) = env[k], env[k + 1]
                if abs(lb - la) < 0.02 or self._x(tb) - self._x(ta) < 4 * POINT_GRAB:
                    continue   # flat, or too short to bend by hand
                tm = (ta + tb) / 2
                lm = volumeline.level_at([[t - ta, lv, c] for t, lv, c in env[k:k + 2]],
                                         tm - ta)
                out.append((QPointF(self._x(tm), self._level_y(lm * vol)), ("bend", i, k)))
        return out

    def _env_at(self, x: float, y: float) -> tuple | None:
        """The point (or bend circle) under (x, y), the nearest; None: none."""
        if self._in_ruler(y):
            return None
        best, near = None, float(POINT_GRAB)
        for pt, what in self._env_points():
            d = ((pt.x() - x) ** 2 + (pt.y() - y) ** 2) ** 0.5
            if d < near and (what[0] == "env" or d < BEND_GRAB):
                best, near = what, d
        return best

    def _on_line(self, x: float, y: float) -> tuple[int, float] | None:
        """(line, seconds) where (x, y) is on a volume line, away from its points:
        a press there puts a point there."""
        if self._in_ruler(y) or not self._loaded() or self.selection is not None:
            return None
        t = self._t(x)
        for i in reversed(self._env_lines()):
            a, b = self._span(i)
            if not a < t < b or (i < 0 and self.big and self._splice_at(t) is not None):
                continue
            env = self._env(i)
            lv = volumeline.level_at([[pt[0] - a, pt[1], pt[2]] for pt in env], t - a)
            if abs(self._level_y(lv * self._vol(i)) - y) <= LINE_GRAB:
                return i, t
        return None

    def _add_point(self, i: int, t: float) -> tuple:
        """A point put on line `i` at `t`, where the line is: ("env", i, k) to drag."""
        env = self._env(i)
        a = env[0][0]
        lv = volumeline.level_at([[pt[0] - a, pt[1], pt[2]] for pt in env], t - a)
        k = next(k for k in range(1, len(env)) if env[k][0] > t)
        env.insert(k, [t, lv, env[k - 1][2]])
        self._set_env(i, env)
        usage.used("edit-wave-point")
        # (stored and read back: the same place, in time order)
        got = self._env(i)
        return ("env", i, min(range(len(got)), key=lambda j: abs(got[j][0] - t)))

    def _drop_point(self, i: int, k: int):
        env = self._env(i)
        if 0 < k < len(env) - 1:
            del env[k]
            self._set_env(i, env)

    def _drag_env(self, what: tuple, x: float, y: float):
        """A point dragged to (x, y): anywhere between its neighbours (the line's ends
        only up and down). A bend circle dragged up or down curves its part."""
        kind, i, k = what
        env = self._env(i)
        if k >= len(env):
            return
        vol = self._vol(i) or 1.0
        if kind == "bend":
            if self._bend0 is None or k + 1 >= len(env):
                return
            y0, c0 = self._bend0
            falls = env[k + 1][1] < env[k][1]
            up = (y0 - y) / BEND_PX
            env[k][2] = round(min(max(c0 + (up if falls else -up), -1.0), 1.0), 3)
        else:
            env[k][1] = min(self._level_of(y) / vol, 1.0)
            if 0 < k < len(env) - 1:
                gap = volumeline.MIN_GAP_S * 2
                env[k][0] = min(max(self._t(x), env[k - 1][0] + gap), env[k + 1][0] - gap)
        self._set_env(i, env)

    def _heard_at(self, ts: np.ndarray) -> np.ndarray:
        """How loud each of the times `ts` plays by the volume lines (1: as it is): the
        joined splices' own lines, or the sound's between its handles times a splice's
        where there's one. The waveform is drawn that much smaller there."""
        out = np.ones(len(ts), np.float32)
        if not self._loaded() or self.selection is not None:
            return out
        for i in (range(len(self.splices)) if self.joined else [-1]):
            env = self._env(i)
            a, b = env[0][0], env[-1][0]
            on = (ts >= a) & (ts <= b)
            if on.any():
                out[on] = volumeline.gain_of([[t - a, h, c] for t, h, c in env],
                                             ts[on] - a) * self._vol(i)
        if not self.joined:
            for i, part in enumerate(self.parts):
                env = self._env(i) if part else []
                if env:
                    a, b = env[0][0], env[-1][0]
                    on = (ts >= a) & (ts <= b)
                    if on.any():
                        out[on] *= volumeline.gain_of([[t - a, h, c] for t, h, c in env],
                                                      ts[on] - a) * self._vol(i)
        return out

    def _on_knob(self, x: float, y: float) -> bool:
        """(x, y) is on a trim handle's grip (at the bottom: it only trims)."""
        if self.joined:
            return False
        r = QRectF(self.rect()).adjusted(0.5, 0.5 + self._top(), -0.5, -0.5)
        near = min(abs(x - self._x(t)) for t in (self.start, self.end)) <= HANDLE_PX
        return near and y >= r.bottom() - KNOB_H - 4

    def _line_cursor(self, x: float, y: float) -> bool:
        """The pointer over the volume line: a point or bend circle (move), the line (a
        point to put there, shown faintly); True when it is (the cursor is set)."""
        if self.locked:
            return False
        ghost = None
        dragging = isinstance(self._drag, tuple) and self._drag[0] in ("env", "bend")
        what = None if self._drag or self._grab or self._on_knob(x, y) else self._env_at(x, y)
        on = None
        if not self._drag and not self._grab and what is None and not self._on_knob(x, y):
            on = self._on_line(x, y)
        if on is not None:
            i, t = on
            a = self._span(i)[0]
            env = self._env(i)
            lv = volumeline.level_at([[pt[0] - a, pt[1], pt[2]] for pt in env], t - a)
            ghost = QPointF(x, self._level_y(lv * self._vol(i)))
        if ghost != self._ghost:
            self._ghost = ghost
            self.update()
        drag = self._drag
        kind = drag[0] if isinstance(drag, tuple) and dragging else what[0] if what else None
        if kind == "bend":
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        elif kind == "env":
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        elif on is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            return False
        self._set_hover(None, None)
        return True

    def _point_menu(self, i: int, k: int, pos: QPoint):
        self._menu = menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addAction(_("Delete point"), lambda: self._drop_point(i, k))
        menu.popup(pos)

    def _splice_edge(self, x: float) -> tuple[int, int] | None:
        """(splice, 0 start / 1 end) whose edge is under `x`, the nearest one."""
        best, near = None, HANDLE_PX + 0.5
        for i, sp in enumerate(self.splices):
            for side in (0, 1):
                d = abs(x - self._x(sp[side]))
                if d < near:
                    best, near = (i, side), d
        return best

    def _ends(self) -> tuple[float, float]:
        """Where the sound's two handles are: the trim's, or joined, the outer edges of
        the first and last splice (the small one has those as its handles then)."""
        if self.joined and self.splices:
            return self.splices[0][0], self.splices[-1][1]
        return self.start, self.end

    def _splice_at(self, t: float) -> int | None:
        """The splice `t` is in (the newest when they overlap)."""
        return next((i for i in range(len(self.splices) - 1, -1, -1)
                     if self.splices[i][0] <= t <= self.splices[i][1]), None)

    def _spans(self) -> list[tuple[float, float]]:
        """The parts that play: the joined splices, or what's between the handles."""
        if self.joined:
            return [(a, b) for a, b in self.splices]
        return [(self.start, self.end)]

    def _kept(self, ts: np.ndarray) -> np.ndarray:
        """Which of the times `ts` (seconds) play."""
        kept = np.zeros(len(ts), bool)
        for a, b in self._spans():
            kept |= (ts >= a) & (ts <= b)
        return kept

    def _gaps(self) -> list[tuple[float, float]]:
        """The parts that don't play, in order."""
        out, at = [], 0.0
        for a, b in sorted(self._spans()):
            if a > at:
                out.append((at, a))
            at = max(at, b)
        if at < self.length:
            out.append((at, self.length))
        return out

    def _gap_xs(self, lo: float, hi: float) -> list[tuple[float, float]]:
        """The parts that don't play in px, held to lo..hi (the sound's ends reach them)."""
        if self._compacted():
            return []
        out = []
        for a, b in self._gaps():
            xa = lo if a <= 0 else max(self._x(a), lo)
            xb = hi if b >= self.length else min(self._x(b), hi)
            if xb - xa > 0.5:
                out.append((xa, xb))
        return out

    # the big one's zoom: `view` is the part of the displayed timeline shown, in seconds
    def zoom(self, factor: float, around: float | None = None):
        if not self._zoom_counted:   # once per sound edited: a scroll sends one per notch
            self._zoom_counted = True
            usage.used("edit-wave-zoom")
        total = self._view_len()
        v0, v1 = self.view
        span = min(max((v1 - v0) / factor, total / MAX_ZOOM), total)
        at = (v0 + v1) / 2 if around is None else self._src_to_disp(around)
        frac = (at - v0) / max(v1 - v0, 1e-9)
        self._set_view(at - frac * span, span)

    def pan(self, seconds: float):
        v0, v1 = self.view
        self._set_view(v0 + seconds, v1 - v0)

    def fit(self):
        self._set_view(0.0, self._view_len())

    def zoomed(self) -> bool:
        return self.view[1] - self.view[0] < self._view_len() - 1e-6

    def _set_view(self, v0: float, span: float):
        v0 = min(max(v0, 0.0), self._view_len() - span)
        self.view = (v0, v0 + span)
        self.update()

    def _area(self) -> tuple[float, float]:
        """(left, width) of where the sound is drawn, in px."""
        return (8.0, max(self.width() - 16.0, 1.0)) if self.big else \
            (4.0, max(self.width() - 8.0, 1.0))

    def _x(self, t: float) -> float:
        left, w = self._area()
        dt = self._src_to_disp(t)
        v0, v1 = self.view if self.big else (0.0, self._view_len())
        return left + w * (dt - v0) / max(v1 - v0, 1e-9)

    def _t(self, x: float) -> float:
        left, w = self._area()
        v0, v1 = self.view if self.big else (0.0, self._view_len())
        d = min(max(v0 + (x - left) / w * (v1 - v0), 0.0), self._view_len())
        return self._disp_to_src(d)

    def wheelEvent(self, e):
        """The big one: scrolling zooms around the pointer (Ctrl+scroll too), Shift+scroll
        or a touchpad's sideways swipe moves along. The small one scrolls the page."""
        if not self.big:
            e.ignore()
            return
        d = e.angleDelta().y() or e.angleDelta().x()
        mods = e.modifiers()
        side = e.angleDelta().x()
        if d and mods & Qt.KeyboardModifier.ControlModifier:
            self.zoom(1.25 ** (d / 120), self._t(e.position().x()))
        elif d and mods & Qt.KeyboardModifier.ShiftModifier:
            v0, v1 = self.view
            self.pan(-(v1 - v0) * 0.1 * d / 120)
        elif side and not e.angleDelta().y():   # a touchpad's sideways swipe
            v0, v1 = self.view
            self.pan(-(v1 - v0) * 0.1 * side / 120)
        elif d:
            self.zoom(1.25 ** (d / 120), self._t(e.position().x()))
        else:
            e.ignore()
            return
        e.accept()

    def takes_middle(self) -> bool:
        """Zoomed in, the middle button drags the wave along (autoscroll.py asks)."""
        return self.big and self.zoomed()

    def mousePressEvent(self, e):
        x, y = e.position().x(), e.position().y()
        tag = self._tag_at(x, y)
        if tag is not None and e.button() in (Qt.MouseButton.LeftButton,
                                              Qt.MouseButton.RightButton):
            if self.locked:
                if e.button() == Qt.MouseButton.LeftButton:
                    self.refused.emit()
            else:
                self._tag_press = tag[0]
            e.accept()
            return
        if e.button() == Qt.MouseButton.RightButton:
            what = self._env_at(x, y)
            if what is not None and what[0] == "env" and not self.locked:
                env = self._env(what[1])
                if 0 < what[2] < len(env) - 1:   # (the line's ends stay)
                    # its menu on letting go, as Windows' are (on the press, the release
                    # landed on Delete point at once)
                    self._rpoint = (what[1], what[2], e.position())
                    e.accept()
                    return
        if self.big and e.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            # zoomed in, the rest of the sound is off to the sides: the right (or middle)
            # button drags it along, like a map; the left one keeps the handles
            if self.zoomed():
                self._grab = (x, self.view[0])
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            # ...and a right click that doesn't drag: a splice's menu (mouseReleaseEvent)
            if e.button() == Qt.MouseButton.RightButton:
                self._rpress = e.position()
            e.accept()
            return
        if self._in_ruler(y) or (not self.big and not self._in_tag_lane(y)
                                 and self._near_play(x)):
            self._drag = "play"
            self._scrub(x, False)
            return
        if self._in_tag_lane(y):
            e.accept()
            return
        if self.big and self._near_play(x):
            # it sweeps through what you're aiming at while it plays: only a drag takes
            # it, a click is a click on the wave (mouseMoveEvent, mouseReleaseEvent)
            self._play_press = e.position()
            return
        self._press_wave(e.position())

    def _press_wave(self, pos: QPointF):
        """A left press on the wave, off the ruler and the playhead."""
        x, y = pos.x(), pos.y()
        if self.locked:
            self._press_locked(x, y)
            return
        point = None if self._on_knob(x, y) else self._env_at(x, y)
        if point is None and not self._on_knob(x, y):
            on = self._on_line(x, y)
            if on is not None:   # on the line: a point there, dragged from now
                point = self._add_point(*on)
        if point is not None:
            self._drag = point
            if point[0] == "bend":
                self._bend0 = (y, self._env(point[1])[point[2]][2])
            return
        ds, de = abs(x - self._x(self.start)), abs(x - self._x(self.end))
        if self.selection is not None:
            a, b = self.selection
            if min(abs(x - self._x(t)) for t in (a, b)) <= HANDLE_PX:
                self._anchor = max((a, b), key=lambda t: abs(x - self._x(t)))
                self._drag = "range"
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                return
            self.clear_range()
        if not self.joined and min(ds, de) <= HANDLE_PX:
            self._drag = "start" if ds <= de else "end"
        elif self.joined and (not self.big or self._compacted()) and self.splices and (
                edge := self._outer_edge(x)) is not None:
            if self._compacted():
                self._edge_spans = [list(sp) for sp in self.splices]
            self._drag = edge   # (moved as a splice's edge is: _move)
        elif self.big:
            edge = self._splice_edge(x)
            if edge is not None:
                self._drag = edge
                return
            self._anchor = self._t(x)
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            if self.joined:
                # joined: a drag selects a part to cut out, wherever it starts; a click
                # picks the splice (a gap: puts it back), on letting go
                self._click = self._gap_at(self._anchor)
                self._drag = "range"
                self._set_hover(None, None)
                return
            self.pick(self._splice_at(self._anchor))
            if self.selected is None and len(self.splices) < soundfx.MAX_SPLICES:
                self._click = self._gap_at(self._anchor)
                self._drag = "range"
                self._set_hover(None, None)
        else:
            # the small one: a drag selects a part to cut out; a click plays from there,
            # or in a gap that was cut out, puts it back (on letting go: mouseReleaseEvent)
            self._anchor = self._t(x)
            self._click = self._gap_at(self._anchor)
            self._drag = "range"
            self.setFocus(Qt.FocusReason.MouseFocusReason)

    def _outer_edge(self, x: float) -> tuple[int, int] | None:
        """The small one, joined: (first splice, 0) or (last splice, 1) when `x` is on
        the sound's start or end handle."""
        a, b = self._ends()
        da, db = abs(x - self._x(a)), abs(x - self._x(b))
        if min(da, db) > HANDLE_PX:
            return None
        return (0, 0) if da <= db else (len(self.splices) - 1, 1)

    def _in_ruler(self, y: float) -> bool:
        return self.big and y < RULER_H + 1

    def _in_tag_lane(self, y: float) -> bool:
        if not self._has_cut_tags():
            return False
        top = RULER_H if self.big else 0.0
        return top <= y < top + TAG_LANE_H + 1

    def _near_play(self, x: float) -> bool:
        """The playhead is under `x`, nearer than any handle or splice edge (where they
        meet, the handle wins: it can't be reached any other way)."""
        if self.play is None:
            return False
        d = abs(x - self._x(self.play))
        others = [abs(x - self._x(t)) for t in (self.start, self.end)] if not self.joined else []
        others += [abs(x - self._x(t)) for sp in self.splices for t in sp]
        others += [abs(x - self._x(t)) for t in self.selection or ()]
        return d <= PLAY_PX and all(d < o for o in others)

    def _grabs_play(self, x: float, y: float) -> bool:
        """A left press here moves where it plays: anywhere on the ruler, or on the
        playhead while it shows."""
        return self._in_ruler(y) or self._near_play(x)

    def _scrub(self, x: float, done: bool):
        t = self._t(x)
        self.play = t
        self.update()
        if done:
            usage.used("edit-wave-seek")
        self.scrubbed.emit(t, done)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape and (self.selection is not None or self._drag == "range"):
            self.clear_range()
            e.accept()
            return
        if e.key() == Qt.Key.Key_Escape and self._edge_spans is not None:
            was_zoomed = self.zoomed()
            self._edge_spans = None
            self._drag = None
            self._sync_view(True, was_zoomed)
            self.update()
            e.accept()
            return
        if e.key() == Qt.Key.Key_Escape and self.selected is not None:
            self.pick(None)      # back to the whole sound, not closing the window
            e.accept()
            return
        super().keyPressEvent(e)

    def event(self, e):
        if e.type() == QEvent.Type.ToolTip and self._tag_hover is not None:
            span = self._gap_span(self._tag_hover)
            if span is not None:
                QToolTip.showText(e.globalPos(), cut_tag_tip(*span), self)
                return True
        if e.type() == QEvent.Type.ToolTip and self._gap_hover is not None:
            QToolTip.showText(e.globalPos(), put_back_tip(), self)
            return True
        if e.type() == QEvent.Type.ToolTip and self._hover is not None:
            a, b = self.splices[self._hover]
            QToolTip.showText(e.globalPos(), splice_tip(self.title(self._hover), a, b), self)
            return True
        return super().event(e)

    def leaveEvent(self, e):
        self._ghost = None
        self._set_hover(None, None)
        self._set_gap_hover(None, None)
        self._set_tag_hover(None, None)
        self.update()
        super().leaveEvent(e)

    def _set_tag_hover(self, g: int | None, pos):
        if g == self._tag_hover:
            return
        self._tag_hover = g
        if g is None:
            QToolTip.hideText()
        elif pos is not None:
            span = self._gap_span(g)
            if span is not None:
                QToolTip.showText(pos, cut_tag_tip(*span), self)
        self.update()

    def _set_gap_hover(self, i: int | None, pos):
        if i == self._gap_hover:
            return
        self._gap_hover = i
        if i is None:
            QToolTip.hideText()
        elif pos is not None:
            QToolTip.showText(pos, put_back_tip(), self)
        self.update()

    def _set_hover(self, i: int | None, pos):
        if i == self._hover:
            return
        self._hover = i
        if i is None:
            QToolTip.hideText()
        elif pos is not None:
            a, b = self.splices[i]
            QToolTip.showText(pos, splice_tip(self.title(i), a, b), self)
        self.update()

    def mouseMoveEvent(self, e):
        if self._grab is not None:
            x0, at = self._grab
            v0, v1 = self.view
            self._set_view(at - (e.position().x() - x0) / self._area()[1] * (v1 - v0), v1 - v0)
        elif self._play_press is not None:
            if (e.position() - self._play_press).manhattanLength() >= PLAY_DRAG_PX:
                self._play_press = None
                self._drag = "play"
                self._scrub(e.position().x(), False)
            return
        elif self._drag == "range":
            self._select_to(e.position().x())
            self.setCursor(Qt.CursorShape.IBeamCursor)
            return
        elif self._drag == "play":
            self._scrub(e.position().x(), False)
            return
        elif isinstance(self._drag, tuple) and self._drag[0] in ("env", "bend"):
            self._drag_env(self._drag, e.position().x(), e.position().y())
        elif self._drag:
            self._move(e.position().x())
        x, y = e.position().x(), e.position().y()
        tag = None if self.locked or self._drag or self._grab else self._tag_at(x, y)
        self._set_tag_hover(tag[0] if tag is not None else None,
                            e.globalPosition().toPoint())
        if tag is not None:
            self._set_gap_hover(None, None)
            self._set_hover(None, None)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            return
        if self._in_tag_lane(y) and not self._drag and not self._grab:
            self._set_gap_hover(None, None)
            self._set_hover(None, None)
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if self._line_cursor(x, y):
            return
        gap = None if self.locked or self._drag or self._grab or self.selection is not None or \
            self._in_ruler(y) else self._gap_at(self._t(x))
        if gap is not None and (self._splice_edge(x) is not None or self._near_play(x)
                                or any(abs(x - self._x(t)) <= HANDLE_PX
                                       for t in self._ends())):
            gap = None
        self._set_gap_hover(gap, e.globalPosition().toPoint())
        if gap is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self._set_hover(None, None)
            return
        if self.locked and not self._drag and self._grab is None:
            i = self._splice_at(self._t(x)) if self.big and not self.cut_view() else None
            seek = self._in_ruler(y) or (not self.big and self.play is not None)
            self.setCursor(Qt.CursorShape.PointingHandCursor if seek or i is not None
                           else Qt.CursorShape.ArrowCursor)
            self._set_hover(None if self._in_ruler(y) else i, e.globalPosition().toPoint())
            return
        if not self.big and not self._drag:
            ends = self._ends()
            handle = any(abs(x - self._x(t)) <= HANDLE_PX
                         for t in (*ends, *(self.selection or ())))
            self.setCursor(Qt.CursorShape.SizeHorCursor if handle or self._near_play(x)
                           else Qt.CursorShape.IBeamCursor)
        if self.big and self._grab is None:
            if not self._drag and self._grabs_play(x, e.position().y()):
                self.setCursor(Qt.CursorShape.PointingHandCursor
                               if self._in_ruler(e.position().y())
                               else Qt.CursorShape.SizeHorCursor)
                self._set_hover(None, None)
                return
            i = self._splice_at(self._t(x)) if self.selection is None else None
            if isinstance(self._drag, tuple):
                i = self._drag[0]
            if self.cut_view():
                i = None   # (no splices on show: one sound)
            self._set_hover(i, e.globalPosition().toPoint())
            if not self._drag:
                ends = () if self.joined else (self.start, self.end)
                handle = any(abs(x - self._x(t)) <= HANDLE_PX
                             for t in (*ends, *(self.selection or ())))
                self.setCursor(Qt.CursorShape.SizeHorCursor if handle or self._splice_edge(x)
                               else Qt.CursorShape.PointingHandCursor
                               if i is not None and not self.joined
                               else Qt.CursorShape.IBeamCursor)

    def mouseReleaseEvent(self, e):
        tag_press, self._tag_press = self._tag_press, None
        if tag_press is not None and e.button() in (Qt.MouseButton.LeftButton,
                                                    Qt.MouseButton.RightButton):
            if not self.locked:
                tag = self._tag_at(e.position().x(), e.position().y())
                if tag is not None and tag[0] == tag_press:
                    self.gap_menu_asked.emit(tag[0], self._tag_popup_pos(tag[1]))
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton and self._play_press is not None:
            pos, self._play_press = self._play_press, None
            self._press_wave(pos)   # never dragged: a click there, nothing held after it
            self._drag, self._bend0 = None, None
            return
        rpoint, self._rpoint = self._rpoint, None
        if e.button() == Qt.MouseButton.RightButton and rpoint is not None:
            i, k, at = rpoint
            if (e.position() - at).manhattanLength() < POINT_GRAB:
                self._point_menu(i, k, e.globalPosition().toPoint())
            return
        rpress, self._rpress = self._rpress, None
        if e.button() == Qt.MouseButton.RightButton and rpress is not None:
            moved = (e.position() - rpress).manhattanLength()
            i = self._splice_at(self._t(e.position().x()))
            if moved < MENU_PX and i is not None and self.selection is None:
                self._grab = None
                self.setCursor(Qt.CursorShape.ArrowCursor)
                self.menu_asked.emit(i, e.globalPosition().toPoint())
                return
        if self._grab is not None:
            self._grab = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if self._drag == "range":
            self._select_to(e.position().x())
            self._drag = None
            gap, self._click = self._click, None
            if self.selection is not None:
                return
            # a click, not a drag
            if gap is not None and not self._compacted():
                self.rejoin(gap)
            elif self.big and self.joined:
                if not self.cut_view():
                    self.pick(self._splice_at(self._anchor))
            elif not self.big and self.play is not None:
                self._scrub(e.position().x(), True)   # plays from there
            return
        if self._drag == "play":
            self._drag = None
            self._scrub(e.position().x(), True)
            return
        if isinstance(self._drag, tuple) and self._drag[0] in ("env", "bend"):
            usage.used("edit-wave-fade")
        if self._edge_spans is not None:
            was_zoomed = self.zoomed()
            self._edge_spans = None
            self._sync_view(True, was_zoomed)
            self.update()
        self._drag, self._bend0 = None, None

    def _move(self, x: float):
        t = self._t(x)
        gap = soundfx.MIN_TRIM_S * 2
        if isinstance(self._drag, tuple) and self._drag[0] in ("env", "bend"):
            return   # (mouseMoveEvent passes the height too: _drag_env)
        if isinstance(self._drag, tuple):   # a splice's edge
            i, side = self._drag
            sp = self.splices[i]
            sp[side] = round(min(t, sp[1] - gap) if side == 0 else max(t, sp[0] + gap), 3)
            sp[0], sp[1] = max(sp[0], 0.0), min(sp[1], self.length)
            self.update()
            self.spliced.emit()
            return
        if self._drag == "start":
            self.start = min(t, self.end - gap)
        else:
            self.end = max(t, self.start + gap)
        self.start, self.end = max(self.start, 0.0), min(self.end, self.length)
        self.update()
        self.moved.emit(self.start, self.end)

    def paintEvent(self, e):
        if self.big:
            self._paint_big()
            return
        T = theme.T
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        full = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(T["border"]), 1))
        p.setBrush(QColor(T["bg"]))
        p.drawRoundedRect(full, 6, 6)
        has_tags = self._has_cut_tags()
        r = full.adjusted(0, TAG_LANE_H if has_tags else 0, 0, 0)
        mid, h = r.center().y(), r.height() / 2 - 6
        left, width = self._area()
        cut = self._compacted()
        x0, x1 = map(self._x, self._ends())
        if len(self.peaks):
            on, off = QColor(T["accent"]), QColor(T["faint"])
            p.setPen(Qt.PenStyle.NoPen)
            if cut:
                n = len(self.peaks)
                cols, ts = self._compacted_columns(
                    np.asarray(self.peaks, np.float32), n, 0.0, self._view_len())
                w = width / n
                gains = self._heard_at(ts)
                for i in range(n):
                    x = left + i * w
                    bh = max(1.0, float(cols[i]) * h)
                    if gains[i] < 0.999:
                        p.setBrush(off)
                        p.drawRect(QRectF(x, mid - bh, max(w - 0.5, 0.6), bh * 2))
                        bh = max(1.0, bh * float(gains[i]))
                    p.setBrush(on)
                    p.drawRect(QRectF(x, mid - bh, max(w - 0.5, 0.6), bh * 2))
            else:
                n = len(self.peaks)
                w = (self.width() - 8) / n
                ts = (np.arange(n) + 0.5) / n * self.length
                kept, gains = self._kept(ts), self._heard_at(ts)
                for i, v in enumerate(self.peaks):
                    x = 4 + i * w
                    bh = max(1.0, float(v) * h)
                    p.setBrush(off)
                    if kept[i] and gains[i] < 0.999:   # (all of it faint, what's heard over it)
                        p.drawRect(QRectF(x, mid - bh, max(w - 0.5, 0.6), bh * 2))
                        bh = max(1.0, bh * float(gains[i]))
                    p.setBrush(on if kept[i] else off)
                    p.drawRect(QRectF(x, mid - bh, max(w - 0.5, 0.6), bh * 2))
        else:
            p.setPen(QColor(T["muted"]))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter,
                       _("Waveform shows once the sound has loaded"))
        if not cut:
            shade = QColor(0, 0, 0, 90)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(shade)
            for xa, xb in self._gap_xs(r.left(), r.right()):
                p.drawRect(QRectF(xa, r.top(), xb - xa, r.height()))
            self._paint_put_back(p, r)
        if has_tags:
            self._paint_cut_tags(p, full, r)
        for x in (x0, x1):
            p.setPen(QPen(QColor(T["text_hi"]), 2))
            p.drawLine(int(x), int(r.top() + 2), int(x), int(r.bottom() - 2))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["text_hi"]))
            p.drawRoundedRect(QRectF(x - 4, r.bottom() - KNOB_H, 8, KNOB_H - 4), 3, 3)
        if len(self.peaks):
            self._paint_levels(p, r)
        if self.selection is not None:
            self._paint_selection(p, r, mid)
        if self.play is not None and len(self.peaks):   # the playhead: thin, no grip
            x = self._x(self.play)
            p.setPen(QPen(QColor(T["text_hi"]), 1.5))
            p.drawLine(QPointF(x, r.top() + 2), QPointF(x, r.bottom() - 2))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["text_hi"]))
            p.drawPolygon([QPointF(x - 4, r.top() + 1), QPointF(x + 4, r.top() + 1),
                           QPointF(x, r.top() + 6)])
        p.end()

    def _compacted_columns(self, src: np.ndarray, n: int, v0: float,
                           v1: float) -> tuple[np.ndarray, np.ndarray]:
        """(peaks, mid source time) for `n` equal columns across display range v0..v1
        when cut parts are compacted out of view."""
        cols = np.zeros(max(n, 0), np.float32)
        mids = np.zeros(max(n, 0), np.float32)
        m = len(src)
        if not m or n <= 0 or self.length <= 0:
            return cols, mids
        d_edges = np.linspace(v0, v1, n + 1)
        d_mids = (d_edges[:-1] + d_edges[1:]) * 0.5
        acc = 0.0
        for a, b in self._disp_spans():
            span = b - a
            da, db = acc, acc + span
            acc = db
            if db <= v0 or da >= v1:
                continue
            ov = (d_edges[1:] > da) & (d_edges[:-1] < db)
            idx = np.flatnonzero(ov)
            if not len(idx):
                continue
            s0 = a + np.clip(d_edges[idx] - da, 0.0, span)
            s1 = a + np.clip(d_edges[idx + 1] - da, 0.0, span)
            i0 = np.clip(np.floor(s0 / self.length * m).astype(int), 0, m - 1)
            i1 = np.clip(np.ceil(s1 / self.length * m).astype(int), i0 + 1, m)
            for k, lo, hi in zip(idx, i0, i1):
                val = float(src[lo:hi].max())
                if val > cols[k]:
                    cols[k] = val
            hit = (d_mids >= da) & (d_mids <= db)
            mids[hit] = a + (d_mids[hit] - da)
        return cols, mids

    def _columns(self, n: int) -> np.ndarray:
        """The loudest peak in each of `n` equal slices of the part in view."""
        src = self.fine if self.fine is not None else np.asarray(self.peaks, np.float32)
        if not len(src) or n <= 0:
            return np.zeros(max(n, 0), np.float32)
        v0, v1 = self.view
        edges = np.linspace(v0, v1, n + 1) / self.length * len(src)
        starts = np.clip(edges[:-1].astype(int), 0, len(src) - 1)
        stop = min(len(src), max(int(np.ceil(edges[-1])), int(starts[-1]) + 1))
        # (reduceat's last slice runs to the end of what it's given: cut at the view's)
        return np.asarray(np.maximum.reduceat(src[:stop], starts), np.float32)

    def _paint_big(self):
        T = theme.T
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        full = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(T["border"]), 1))
        p.setBrush(QColor(T["bg"]))
        p.drawRoundedRect(full, 8, 8)
        has_tags = self._has_cut_tags()
        cut = self.cut_view()
        ruler_bottom = full.top() + RULER_H
        r = full.adjusted(0, RULER_H + (TAG_LANE_H if has_tags else 0), 0, 0)
        left, width = self._area()
        v0, v1 = self.view
        # the ruler: a labelled tick every `step`, small ones between (display seconds)
        p.setPen(QPen(QColor(T["border"]), 1))
        p.drawLine(QPointF(full.left() + 1, ruler_bottom), QPointF(full.right() - 1, ruler_bottom))
        f = p.font()
        f.setPointSizeF(f.pointSizeF() * 0.85)
        p.setFont(f)
        label_w = p.fontMetrics().horizontalAdvance("00:00.00") + 16
        per_s = width / max(v1 - v0, 1e-9)
        # room for two labels' width between labels: an easy-to-read ruler
        step = next((s for s in STEPS if s * per_s >= label_w * 2), STEPS[-1])
        minor = step / (4 if step in (0.2, 1, 2, 60, 120) else 5)
        k = int(np.floor(v0 / minor))
        while k * minor <= v1 + 1e-9:
            dt = k * minor
            x = left + width * (dt - v0) / max(v1 - v0, 1e-9)
            if x >= left - 0.5:
                whole = abs(dt / step - round(dt / step)) < 1e-6
                p.setPen(QPen(QColor(T["muted"] if whole else T["faint"]), 1))
                p.drawLine(QPointF(x, ruler_bottom - (7 if whole else 3)),
                           QPointF(x, ruler_bottom))
                if whole and x + label_w - 12 <= full.right():
                    p.drawText(QRectF(x + 3, full.top() + 1, label_w, RULER_H - 6),
                               Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                               ruler_text(dt, step))
            k += 1
        # (the loudest peak stays just under the level line's full volume)
        mid = r.center().y()
        h = mid - (r.top() + self._level_top_pad()) - 3
        n = int(width // COL_PX)
        if n > 0 and (self.fine is not None or len(self.peaks)):
            on, off = QColor(T["accent"]), QColor(T["faint"])
            if cut:
                src = self.fine if self.fine is not None else np.asarray(self.peaks, np.float32)
                cols, ts = self._compacted_columns(src, n, v0, v1)
                kept_at = np.ones(n, bool)
            else:
                cols = self._columns(n)
                ts = v0 + (np.arange(n) + 0.5) / n * (v1 - v0)
                kept_at = self._kept(ts)
            gains = self._heard_at(ts)
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(n):
                x = left + i * COL_PX
                kept = bool(kept_at[i])
                bh = max(1.0, float(cols[i]) * h)
                p.setBrush(off)
                if kept and gains[i] < 0.999:   # (all of it faint, what's heard over it)
                    p.drawRect(QRectF(x, mid - bh, COL_PX - 0.6, bh * 2))
                    bh = max(1.0, bh * float(gains[i]))
                p.setBrush(on if kept else off)
                p.drawRect(QRectF(x, mid - bh, COL_PX - 0.6, bh * 2))
        else:
            p.setPen(QColor(T["muted"]))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter,
                       _("Waveform shows once the sound has loaded"))
        p.setPen(QPen(QColor(T["border"]), 1))
        p.drawLine(QPointF(left, mid), QPointF(left + width, mid))
        if not cut:
            # what doesn't play: shaded and hatched
            shade = QColor(0, 0, 0, 40 if theme.is_light() else 110)
            hatch = QColor(T["muted"])
            hatch.setAlpha(55)
            for a, b in self._gap_xs(r.left() + 1, r.right() - 1):
                band = QRectF(a, r.top() + 1, b - a, r.height() - 2)
                p.fillRect(band, shade)
                p.fillRect(band, QBrush(hatch, Qt.BrushStyle.BDiagPattern))
        if has_tags:
            self._paint_cut_tags(p, full, r)
        # the level lines go on top of the splices (_paint_levels)
        # the handles (the joined splices have their own; compacted cuts keep outer ends)
        p.setClipRect(r)
        ends = self._ends() if cut else () if self.joined else (self.start, self.end)
        for x in map(self._x, ends):
            p.setPen(QPen(QColor(T["text_hi"]), 2))
            p.drawLine(QPointF(x, r.top() + 2), QPointF(x, r.bottom() - 2))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["text_hi"]))
            p.drawRoundedRect(QRectF(x - 5, r.bottom() - KNOB_H, 10, KNOB_H - 4), 3, 3)
        if cut:
            self._paint_selection(p, r, mid)
        else:
            self._paint_splices(p, r, mid)
        self._paint_levels(p, r)
        p.setClipping(False)
        if self.play is not None:
            pd = self._src_to_disp(self.play)
            if v0 <= pd <= v1:
                x = self._x(self.play)
                p.setPen(QPen(QColor(T["accent2"]), 1.6))
                p.drawLine(QPointF(x, full.top() + 4), QPointF(x, r.bottom() - 2))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(T["accent2"]))
                p.drawPolygon([QPointF(x - 5, full.top() + 3), QPointF(x + 5, full.top() + 3),
                               QPointF(x, full.top() + 10)])
        p.end()

    def _paint_cut_tags(self, p: QPainter, full: QRectF, r: QRectF):
        """Dedicated tag lane with subtle dashed cut seams and clickable pills."""
        tags = self._cut_tags()
        if not tags:
            return
        T = theme.T
        dpr = self.devicePixelRatioF() or 1.0
        # subtle divider separating the tag lane from the waveform peaks
        div = QColor(T["border"])
        div.setAlpha(160)
        p.setPen(QPen(div, 1))
        p.drawLine(QPointF(full.left() + 1, r.top()), QPointF(full.right() - 1, r.top()))
        # seam lines through the waveform (resting first so hovered/open draws on top)
        ordered = sorted(tags, key=lambda item: item[0] in (self._tag_hover, self._tag_open))
        for g, ax, _span, _rect in ordered:
            active = g in (self._tag_hover, self._tag_open)
            if active:
                glow = QColor(T["accent"])
                glow.setAlpha(44)
                p.fillRect(QRectF(ax - 3.0, r.top() + 1.0, 6.0, r.height() - 2.0), glow)
                seam = QPen(QColor(T["accent"]), 1.5)
            else:
                c = QColor(T["muted"])
                c.setAlpha(185)
                seam = QPen(c, 1.2, Qt.PenStyle.DashLine)
            p.setPen(seam)
            p.drawLine(QPointF(ax, r.top() + 1.0), QPointF(ax, r.bottom() - 2.0))
            # small notch in the tag lane pointing straight onto the cut seam
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["accent"] if active else T["muted"]))
            p.drawPolygon([QPointF(ax - 3.5, r.top() - 4.0),
                           QPointF(ax + 3.5, r.top() - 4.0),
                           QPointF(ax, r.top())])
        # clickable pill tags in the lane above the wave
        p.save()
        p.setFont(self._tag_font())
        for g, ax, span, rect in ordered:
            active = g in (self._tag_hover, self._tag_open)
            # leader tick only when overlap nudging pushed the pill past its seam
            if not (rect.left() - 1.0 <= ax <= rect.right() + 1.0):
                tick = QColor(T["accent"] if active else T["muted"])
                p.setPen(QPen(tick, 1.0))
                p.drawLine(QPointF(rect.center().x(), rect.bottom()),
                           QPointF(ax, r.top() - 3.0))
            bg = QColor(T["accent"] if active else T["card_hi"])
            edge = QColor(T["accent"] if active else T["border_hi"])
            ink = QColor(T["on_accent"] if active else T["text"])
            p.setPen(QPen(edge, 1.0))
            p.setBrush(bg)
            p.drawRoundedRect(rect, rect.height() / 2.0, rect.height() / 2.0)
            pm = icons.pixmap("trash", max(1, round(TAG_ICON * dpr)), ink.name())
            pm.setDevicePixelRatio(dpr)
            ix = rect.left() + TAG_PAD
            iy = rect.center().y() - TAG_ICON / 2.0
            p.drawPixmap(QPointF(ix, iy), pm)
            p.setPen(ink)
            tx = ix + TAG_ICON + TAG_ICON_GAP
            tr = QRectF(tx, rect.top(), max(rect.right() - TAG_PAD - tx, 1.0), rect.height())
            p.drawText(tr, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       cut_tag_text(span[1] - span[0]))
        p.restore()

    def _paint_splices(self, p: QPainter, r: QRectF, mid: float):
        """Each splice: a lit band with an edge to drag at each end and its number on a
        badge at the bottom (its name, or "Splice 2" while the pointer is on it); the one
        being made:
        a tinted selection with handles at both ends."""
        T = theme.T
        edge_c = QColor(T["text_hi"])
        fm = p.fontMetrics()
        for i, (a, b) in enumerate(self.splices):
            xa, xb = self._x(a), self._x(b)
            if xb < r.left() or xa > r.right():
                continue
            hover = i == self._hover
            picked = i == self.selected
            band = QColor(T["accent"] if picked else T["text_hi"])
            band.setAlpha(60 if picked else 46 if hover else 22)
            p.fillRect(QRectF(xa, r.top() + 1, xb - xa, r.height() - 2), band)
            if picked:   # the one the panels edit: framed in the accent colour
                p.setPen(QPen(QColor(T["accent"]), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(QRectF(xa + 1, r.top() + 2, xb - xa - 2, r.height() - 4))
            for x in (xa, xb):
                p.setPen(QPen(edge_c, 2))
                p.drawLine(QPointF(x, r.top() + 2), QPointF(x, r.bottom() - 2))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(edge_c)
                p.drawRoundedRect(QRectF(x - 3.5, r.bottom() - 16, 7, 12), 2, 2)
            text = self.title(i) if hover or picked or self.names[i] else str(i + 1)
            own = " fx" if self.has_own(i) else ""   # settings of its own (not just fades)
            if self.names[i]:   # a long name is cut to its splice (never past two letters)
                room = max(xb - xa - 28 - fm.horizontalAdvance(own), fm.horizontalAdvance("WW…"))
                text = fm.elidedText(text, Qt.TextElideMode.ElideRight, int(room))
            text += own
            w = max(BADGE_H, fm.horizontalAdvance(text) + 12)
            bx = min(max(xa + 8, r.left() + 2), max(xb - w - 8, r.left() + 2))
            badge = QRectF(bx, r.bottom() - BADGE_H - 4, w, BADGE_H)   # (the level line over it)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["accent"]))
            p.drawRoundedRect(badge, BADGE_H / 2, BADGE_H / 2)
            p.setPen(QColor(T["on_accent"]))
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)
        if self.selection is not None:
            self._paint_selection(p, r, mid)

    def _paint_put_back(self, p: QPainter, r: QRectF):
        """The gap under the pointer: lit, with "Put back" on it when that fits."""
        span = None if self._gap_hover is None else self._gap_span(self._gap_hover)
        if span is None:
            return
        T = theme.T
        xa, xb = self._x(span[0]), self._x(span[1])
        xa, xb = max(xa, r.left() + 1), min(xb, r.right() - 1)
        if xb <= xa:
            return
        lit = QColor(T["accent2"])
        lit.setAlpha(45)
        p.fillRect(QRectF(xa, r.top() + 1, xb - xa, r.height() - 2), lit)
        text = _("Put back")
        fm = p.fontMetrics()
        w = fm.horizontalAdvance(text) + 14
        if w > xb - xa - 4:
            return   # (too narrow: the tooltip says it)
        pill = QRectF((xa + xb - w) / 2, r.center().y() - BADGE_H / 2, w, BADGE_H)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(T["accent"]))
        p.drawRoundedRect(pill, BADGE_H / 2, BADGE_H / 2)
        p.setPen(QColor(T["on_accent"]))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_selection(self, p: QPainter, r: QRectF, mid: float):
        """The part being selected: tinted, with a handle at each end."""
        if self.selection is not None:
            T = theme.T
            xa, xb = map(self._x, self.selection)
            ink = QColor(T["accent2"])
            band = QColor(ink)
            band.setAlpha(55)
            p.fillRect(QRectF(xa, r.top() + 1, xb - xa, r.height() - 2), band)
            p.setBrush(ink)
            p.setPen(QPen(ink, 2))
            for x in (xa, xb):
                p.drawLine(QPointF(x, r.top() + 2), QPointF(x, r.bottom() - 2))
                p.drawRoundedRect(QRectF(x - 3, mid - 10, 6, 20), 2, 2)

    def _paint_levels(self, p: QPainter, r: QRectF):
        """Each splice's volume line over its waveform (and the sound's, while its
        handles play): full volume near the top, silence on the middle line. A dot on
        each point, a small circle halfway along each slope (it curves it), a faint dot
        where a click would put a point; on the big one, each fade's length beside it.
        Hidden while the range handles are active."""
        if self.selection is not None or not self._loaded():
            return
        T = theme.T
        p.save()
        p.setClipRect(r)
        p.setBrush(Qt.BrushStyle.NoBrush)
        fm = p.fontMetrics()
        # the sound's line only where no splice is (theirs are drawn there)
        outside = QRegion(r.toAlignedRect())
        if self.big:
            for a, b in self.splices:
                xa, xb = self._x(a), self._x(b)
                outside -= QRegion(QRectF(xa, r.top(), xb - xa, r.height()).toAlignedRect())
        for i in self._env_lines():
            env, vol = self._env(i), self._vol(i)
            a, b = env[0][0], env[-1][0]
            xa, xb = self._x(a), self._x(b)
            if xb < r.left() or xa > r.right():
                continue
            # (curved parts in short steps, as many as there are pixels to fill)
            steps = int(min(max(xb - xa, 2.0), 4000.0) / 2) + 1
            ts = np.unique(np.concatenate([np.linspace(a, b, steps), [t for t, *_r in env]]))
            lv = volumeline.gain_of([[t - a, h, c] for t, h, c in env], ts - a)
            pts = [QPointF(self._x(t), self._level_y(float(v) * vol)) for t, v in zip(ts, lv)]
            if i < 0:
                p.setClipRegion(outside)
            p.setPen(QPen(QColor(T["text_hi"]), 1.6))
            p.drawPolyline(pts)
            p.setClipRect(r)
            if not self.big or len(env) < 3:
                continue
            fi, fo = volumeline.fades(volumeline.store([[t - a, h, c] for t, h, c in env],
                                                       b - a), b - a)
            boxes: list[QRectF] = []
            for text, fade, at, right in ((_("Fade in"), fi, env[1], True),
                                         (_("Fade out"), fo, env[-2], False)):
                if fade <= 0:
                    continue
                words = f"{text} {fade:.1f} s"
                tw = fm.horizontalAdvance(words) + 10
                ax, ay = self._x(at[0]), self._level_y(at[1] * vol)
                bx = ax + 8 if right else ax - 8 - tw
                lo, hi = xa + POINT_R + 4, xb - POINT_R - 4 - tw
                if hi >= lo:   # (inside its line's ends: a long fade's isn't on a dot)
                    bx = min(max(bx, lo), hi)
                box = QRectF(bx, ay + 6, tw, 16)
                for o in boxes:   # on the other one: beside it, while there's room
                    if box.intersects(o.adjusted(-2, -2, 2, 2)) and \
                            o.right() + 6 + tw <= xb - POINT_R - 4:
                        box.moveLeft(o.right() + 6)
                while any(box.intersects(o.adjusted(-2, -2, 2, 2)) for o in boxes):
                    box.translate(0, 20)   # (a short splice: one under the other)
                boxes.append(box)
                back = QColor(T["bg"])
                back.setAlpha(200)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(back)
                p.drawRoundedRect(box, 4, 4)
                p.setPen(QColor(T["text_hi"]))
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, words)
        for pt, (kind, _i, _k) in self._env_points():
            if kind == "bend":   # a small ring: it curves the part it's on
                p.setPen(QPen(QColor(T["text_hi"]), 1.5))
                p.setBrush(QColor(T["bg"]))
                p.drawEllipse(pt, BEND_R, BEND_R)
            else:
                p.setPen(QPen(QColor(T["bg"]), 1.5))
                p.setBrush(QColor(T["accent"]))
                p.drawEllipse(pt, POINT_R, POINT_R)
        if self._ghost is not None:   # where a click puts a point
            c = QColor(T["accent"])
            c.setAlpha(120)
            p.setPen(QPen(QColor(T["text_hi"]), 1, Qt.PenStyle.DotLine))
            p.setBrush(c)
            p.drawEllipse(self._ghost, POINT_R, POINT_R)
        p.restore()
