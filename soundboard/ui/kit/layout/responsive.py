"""Keeps the main window usable at any size, down to where it becomes the mini player.

Each part of the window registers "steps": a way to make itself smaller (hide a
label, drop a button's text, stack two columns) with a priority. On every resize
all steps are undone, then applied in priority order, lowest first, only while
the window's content still doesn't fit. So a big window shows everything, and a
small one keeps the controls that matter most (pads, play / stop, the radio's
LIVE button, the mic's send box) and hides the rest.

Only register widgets whose visibility nothing else manages: undoing a step shows
them again.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager

from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt
from shiboken6 import isValid as qt_valid
from PySide6.QtWidgets import QBoxLayout, QLabel, QLayout, QPushButton, QWidget

from soundboard.ui.kit.visuals import icons

Step = tuple[int, str, Callable[[bool], object]]   # (priority, "w" / "h", apply(compact))

BODY_SIDE = 22         # the gap beside the tab rail (the cards add their edge's 2)...
BODY_SIDE_TIGHT = 10   # ...in a narrow window
BODY_END = 12          # ...and at the window's edge, where the pages' scroll bars are
BODY_FOOT = 16         # under the foot's panel
SEARCH_MIN_W = 220    # the Sounds tab's search box, until the window gets narrow
SEARCH_TIGHT_W = 130  # ...then this, until it gets very narrow
# ...and its most: a few words go in it, so past this it's only a longer empty bar
# (456 px at 1180x720, so normal windows are unchanged). The seek bar, the levels and
# the drop box still follow the window: wider is useful there.
SEARCH_MAX_W = 480

MIN_SIZE = QSize(260, 120)   # the mini player (see FitControl._refit)


@contextmanager
def hold_updates(widget: QWidget):
    """Keep nested layout changes inside the caller's paint transaction."""
    enabled = widget.updatesEnabled()
    if enabled:
        widget.setUpdatesEnabled(False)
    try:
        yield
    finally:
        if enabled:
            # Commit the visible layout before painting resumes. Hidden pages
            # must keep their deferred layout until they are shown.
            layout = widget.layout()
            if layout is not None:
                layout.activate()
            widget.setUpdatesEnabled(True)


def _visible_layouts(root: QWidget, hidden: list | None = None) -> list[QLayout]:
    """The layouts of root and what of it is shown. `hidden` gets the own layout of each
    hidden part (a tab out of sight): not measured, but what it asks for still counts
    when a fit is kept (Fitter._start_from_kept)."""
    layouts = []
    direct = Qt.FindChildOption.FindDirectChildrenOnly
    pending = [root]
    while pending:
        widget = pending.pop()
        layout = widget.layout()
        if layout is not None:
            layouts.append(layout)
            layouts.extend(layout.findChildren(QLayout))
        for child in widget.findChildren(QWidget, options=direct):
            if child.isWindow():
                continue
            if not child.isHidden():
                pending.append(child)
            elif hidden is not None and child.layout() is not None:
                hidden.append(child.layout())
    return layouts


def settle_layouts(rounds: int = 4):
    """Run the layout passes a change set off, now. Qt runs one pass per turn of the
    event loop and can paint between them: a row that lost a line kept its old height
    for a frame with its contents moved, then closed up (a visible jitter)."""
    for _ in range(rounds):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)


@contextmanager
def settled(widget: QWidget):
    """A change that moves things inside `widget`, painted once: where everything
    ends up, never a step on the way there."""
    with hold_updates(widget):
        yield
        settle_layouts()


def touch(*widgets: QWidget):
    """Mark every layout above `widgets` as stale. Qt does this itself for widgets
    on screen, but not for ones on a tab that isn't showing, and the tab widget's
    minimum size counts every tab."""
    for w in widgets:
        p = w.parentWidget()
        while p is not None:
            if p.layout() is not None:
                _invalidate(p.layout())
            p.updateGeometry()   # drops the size its parent's layout cached for it
            p = p.parentWidget()


def _invalidate(layout):
    """A layout and the rows / columns nested in it (each caches its own size).

    The nested ones are found as the layout's children, never with itemAt(): that
    gives each item a Python wrapper the layout keeps, and a page removed from a
    QStackedWidget (Radio switched off) frees its item behind PySide's back. The next
    object made at that address then got the dead wrapper: a native crash."""
    layout.invalidate()
    for sub in layout.findChildren(QLayout):
        sub.invalidate()


def hide(*widgets: QWidget) -> Callable[[bool], None]:
    def apply(compact: bool):
        for w in widgets:
            w.setVisible(not compact)
        touch(*widgets)
    return apply


def icon_only(button: QPushButton) -> Callable[[bool], None]:
    """Drop a button's text but keep its icon (its tooltip still explains it).

    The full text is kept in the "full_text" property, read back when it grows again,
    so a label the app changes meanwhile (set that property too) isn't lost. A button
    with a "short_text" property keeps that word instead (an icon alone said nothing to
    someone new)."""
    def apply(compact: bool):
        button.setProperty("compact", compact)
        if compact:
            short = button.property("short_text") or ""
            if button.text() and button.text() != short:
                button.setProperty("full_text", button.text())
            button.setText(short)
        elif button.property("full_text") and button.text() in (
                "", button.property("short_text") or ""):
            # (a short_text button kept its word while compact: it goes back too, or
            # "Listen" stayed after the window grew again)
            button.setText(button.property("full_text"))
        icons.text_gap(button)
        touch(button)
    return apply


def label_icon(label: QLabel, name: str) -> Callable[[bool], None]:
    """A label's words become an icon; its tooltip and accessible name still say them.
    The words it gets back are its "full_text" property when it has one (a title the
    user renamed meanwhile), else the ones it had."""
    full = label.text()
    if not label.accessibleName():
        label.setAccessibleName(full)

    def apply(compact: bool):
        if compact:
            icons.set_label_icon(label, name)
        else:
            icons.clear_label_icon(label)
            label.setText(label.property("full_text") or full)
        touch(label)
    return apply


def stack(layout: QBoxLayout) -> Callable[[bool], None]:
    """Side-by-side columns become one column."""
    def apply(compact: bool):
        layout.setDirection(QBoxLayout.Direction.TopToBottom if compact
                            else QBoxLayout.Direction.LeftToRight)
    return apply


class FitWidth(QWidget):
    """What a scroll area holds when its content fits itself to the width it's given
    (rows that tighten, tiles that re-flow): it's never wider than the scroll area,
    so the content gets that width instead of running off the edge. Pair it with
    the scroll area's horizontal bar off."""

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self):
        return QSize(0, super().sizeHint().height())


class Fitter:
    """Steps are applied lowest priority first, per axis, and undone in reverse.

    Incremental: a resize only touches the steps at the edge it crossed, so dragging
    the window's border doesn't show and hide every registered widget on each mouse
    move (that made parts of the window flash in two places while resizing)."""

    def __init__(self, root: QWidget):
        self.root = root
        self.steps: list[Step] = []
        # applied step index -> the (width, height) it was applied at, and whether it
        # went for the other axis' sake (the diagonal pass in fit)
        self._at: dict[int, tuple[int, int, bool]] = {}
        # while fit() runs: the root's layouts (found once, not on every measure) and
        # the last need() (good until a step is applied or undone)
        self._layouts: list[QLayout] | None = None
        self._hidden: list[QLayout] = []   # hidden parts' own layouts (_visible_layouts)
        self._known: QSize | None = None
        # parts of the window no step changes anything in (the Setup page): measured
        # afresh once a fit, then only if a step's touch() says so. Its cards took most
        # of every measure while it showed. `_again`: the layouts each later need() of
        # this fit measures afresh (None: the first one, all of them)
        self.still: list[QWidget] = []
        self._again: list[QLayout] | None = None
        # a step (its apply function's id) -> the least room the window needs with it
        # undone (set_least): not tried in _give_back when that's already too much
        self._least: dict[int, Callable[[], int]] = {}
        # the window's edge is being dragged (FitControl.live): need() trusts the sizes
        # Qt has cached, a step's touch() having dropped those it changed. Walking and
        # invalidating every layout made Qt measure the whole window again on each
        # mouse move; a fit with live off, on release, measures it all fresh
        self.live = False
        # bumped when the steps change or some are tried again: what applied() gave
        # before may not fit any more (FitControl._fit_setup_tab)
        self.changes = 0
        # steps that help only their own axis (by apply function): never tried for the
        # other one in fit's diagonal pass
        self._own_axis: set[int] = set()
        # the next fit tries every applied step again, grown or not (retry_all)
        self._retry_all = False
        # putting steps back (reset, restore): a step can ask for a refit as it goes (a
        # voice's bar moving does), which must wait until they're all back. Fitted half
        # way through, what that fit hid was then forgotten, so it never came back
        self.undoing = False
        # what a fit ended on, by where it started (see _start_from_kept). Only asked for on
        # a hop between tabs (kept_ok), which does the same fits over and over at one size
        self.kept_ok = False
        self.where: Callable[[], object] = lambda: None   # the page it's fitted for
        # called once a fit knows where it starts, before it measures: a part that put
        # off what a step asked while its size didn't count (VoicePanel.place_bars) does
        # it now. Each returns whether it changed anything
        self.before_measure: list[Callable[[], bool]] = []
        self._kept: dict = {}
        self._kept_for: tuple | None = None

    def add(self, priority: int, axis: str, apply: Callable[[bool], object],
            cross: bool = True):
        self.reset()
        self.changes += 1
        if not cross:
            self._own_axis.add(id(apply))
        self.steps.append((priority, axis, apply))
        self.steps.sort(key=lambda s: s[0])   # stable: same priority keeps its order

    def set_least(self, apply: Callable[[bool], object], least: Callable[[], int]):
        """`least()`: along the step's axis, no less than this is needed with it undone.
        For a step that's dear to undo and do again, only to see that it doesn't fit."""
        self._least[id(apply)] = least

    def extend(self, steps: list[Step]):
        """A tab's steps. Its width steps give up width only: a page too tall for the
        window took the Radio tab's map and buttons in fit's diagonal pass, for no height
        gained, and at the same size nothing brought them back."""
        for priority, axis, apply in steps:
            self.add(priority, axis, apply, cross=axis != "w")

    def remove(self, steps: list[Step]):
        """Drop steps (by their apply function), e.g. those of a panel being replaced.
        Everything is undone first, so call it while the old panel still exists."""
        gone = {id(s[2]) for s in steps}
        self.reset()
        self.changes += 1
        self.steps = [s for s in self.steps if id(s[2]) not in gone]

    def retry(self, steps: list[Step]):
        """Undo these steps (by their apply function) if they're applied, so the next
        fit() applies them again only if they're still needed: for a part whose own
        size changed without the window's (the download bar showing a longer list)."""
        again = {id(s[2]) for s in steps}
        self.changes += 1
        for i in sorted(self._at, reverse=True):
            if id(self.steps[i][2]) in again:
                self.steps[i][2](False)
                del self._at[i]
        self._known = None

    def retry_all(self):
        """The next fit tries every applied step again, even at a size no bigger than
        the one it went at: what else needed the room then (the Voice tab while the
        window was the mini player) may have shrunk since, and the player bar's name,
        speed and volume stayed hidden at a size they fit. Not on every fit: undoing
        and redoing steps on each resize step made them flash."""
        self._retry_all = True

    def reset(self):
        """Undo every step (everything shows again)."""
        self.undoing = True
        try:
            for i in sorted(self._at, reverse=True):
                self.steps[i][2](False)
        finally:
            self.undoing = False
        self._at.clear()

    def applied(self) -> dict[int, tuple[int, int, bool]]:
        """What has given way now, for restore(): each step (its apply function's id)
        and the size it was applied at."""
        return {id(self.steps[i][2]): at for i, at in self._at.items()}

    def restore(self, applied: dict[int, tuple[int, int, bool]]):
        """Back to what applied() gave, on the same steps: the others undone, the
        missing ones applied, nothing measured (fit() checks it after)."""
        where = {id(s[2]): i for i, s in enumerate(self.steps)}
        self.undoing = True
        try:
            for i in sorted(self._at, reverse=True):
                if id(self.steps[i][2]) not in applied:
                    self.steps[i][2](False)
                    del self._at[i]
            for i in sorted(where[k] for k in applied if k in where):
                if i not in self._at:
                    self.steps[i][2](True)
                self._at[i] = applied[id(self.steps[i][2])]
        finally:
            self.undoing = False
        self._known = None

    def need(self) -> QSize:
        """The smallest size the root's content fits now, measured fresh: a step that
        changed a text deep in a row (the status pill getting its long words back)
        left a nested layout's cached size behind, so growing 640 -> 900 px wide with
        search results brought back more than fits and the main window fell into the
        mini player. ~250 layouts: well under a millisecond, but fit() used to
        measure 5-6 times a resize step; inside it, it's measured again only after a
        step changed something."""
        if self._known is not None:
            return QSize(self._known)
        if not self.live:
            for lay in (self._again if self._again is not None
                        else self._layouts if self._layouts is not None
                        else _visible_layouts(self.root)):
                if qt_valid(lay):
                    lay.invalidate()
        need = self.root.minimumSizeHint()
        if self._layouts is not None:
            self._known = QSize(need)
            if self._again is None:
                still = {id(lay) for part in self.still if qt_valid(part)
                         for lay in part.findChildren(QLayout)}
                self._again = [lay for lay in self._layouts if id(lay) not in still]
        return need

    def _over(self, size: QSize, axis: str) -> bool:
        need = self.need()
        return (need.width() > size.width() if axis == "w"
                else need.height() > size.height())

    def _apply(self, i: int, on: bool):
        self.steps[i][2](on)
        self._known = None   # measure again

    def _fits(self, size: QSize) -> bool:
        return not (self._over(size, "w") or self._over(size, "h"))

    def _give_back(self, new: list[int], size: QSize):
        """Undo the steps in `new` (applied in that order, until it fit) that weren't
        needed after all, last first. Steps go in order until one fits, and the ones
        before it may not have narrowed the widest part: at 1100 px the levels strip
        was it, and the speed button, the radio's volume and Say's Stop went first for
        nothing, staying hidden until the window grew past 1100."""
        for i in reversed(new[:-1]):
            _, axis, step = self.steps[i]
            least = self._least.get(id(step))
            if least is not None:
                self.need()   # (its sizes fresh)
                if least() > (size.width() if axis == "w" else size.height()):
                    continue
            self._apply(i, False)
            if self._fits(size):
                del self._at[i]
            else:
                self._apply(i, True)

    def _start_from_kept(self, size: QSize):
        """A hop between tabs: with the same steps on, the same page, the same size and every
        layout asking for the same room (not just the window: what isn't the widest now may
        be with a step undone, and a step kept hidden for nothing stays hidden), a fit ends
        where it did last time, so it starts from there (the checks below still run, once).
        Working it out again measured the whole window 20-40 times and undid and redid 40-70
        steps, for each click through Setup and Settings. Returns what to keep the result
        under (None: not this fit)."""
        use, self.kept_ok = self.kept_ok, False
        if not use or self.live:
            return None
        self.need()   # (every shown layout measured afresh)
        for lay in self._hidden:   # ...and these: Qt leaves the rows nested in a hidden
            if qt_valid(lay):      # part with the size they had
                _invalidate(lay)
        asked = []
        for lay in (*(self._layouts or ()), *self._hidden):
            if not qt_valid(lay):
                continue
            least = lay.minimumSize()
            asked += (least.width(), least.height())
        now = (size.width(), size.height(), self.changes)
        if now != self._kept_for:
            self._kept_for, self._kept = now, {}
        key = (self.where(), self._retry_all, tuple(asked), frozenset(self.applied().items()))
        ended = self._kept.get(key)
        if ended is not None:
            self._retry_all = False
            self.restore(ended)
        return key

    def fit(self, size: QSize) -> QSize:
        """Apply as few steps as it takes for the content to fit `size`. Returns
        need() for what it left."""
        dim = {"w": size.width(), "h": size.height()}
        # found once for the whole fit, not on each need(): with a few hundred pads the
        # search through every widget took longer than the measuring (a step only
        # shows, hides or retitles things, so the layouts stay the same meanwhile)
        self._hidden = []
        self._layouts = [] if self.live else _visible_layouts(self.root, self._hidden)
        self._again = None
        self._known = None
        with hold_updates(self.root):
            keep_as = self._start_from_kept(size)
            if any([sync() for sync in self.before_measure]):
                self._known = None
            new: list[int] = []   # applied by this fit
            for axis in ("h", "w"):   # hiding the mixer (height) narrows the window too
                for i, (_, ax, _fn) in enumerate(self.steps):
                    if ax != axis or i in self._at:
                        continue
                    if not self._over(size, axis):
                        break
                    self._apply(i, True)
                    self._at[i] = (dim["w"], dim["h"], False)
                    new.append(i)
            # still over (a diagonal drag): the other axis' steps can help too (hiding
            # the mixer narrows the window), so try them before anyone calls it too small
            for i in range(len(self.steps)):
                if self._fits(size):
                    break
                if i not in self._at and id(self.steps[i][2]) not in self._own_axis:
                    self._apply(i, True)
                    self._at[i] = (dim["w"], dim["h"], True)
                    new.append(i)
            self._give_back(new, size)
            # grown: bring back what fits again, last-hidden first. Height first: the mixer
            # needs the width steps still on to come back, and those given back while it
            # was hidden left it hidden at a size it fits (back from the mini player)
            # (trying everything again: height once more after, the width steps on until then
            # can take height, as the shut rail and the search box on its own row do)
            for axis in ("h", "w", "h") if self._retry_all else ("h", "w"):
                for i in sorted((i for i in self._at if self.steps[i][1] == axis),
                                reverse=True):
                    if i not in self._at:
                        continue   # given back meanwhile
                    w, h, cross = self._at[i]
                    grown = dim[axis] > (w if axis == "w" else h)
                    if cross:   # hidden for the other axis: that one growing counts too
                        grown = grown or (dim["h"] > h if axis == "w" else dim["w"] > w)
                    # no bigger than when it had to go (unless retry_all() asked)
                    if not grown and (not self._retry_all or i in new):
                        continue
                    self._apply(i, False)
                    if self._fits(size):
                        del self._at[i]
                        continue
                    # still too big: the steps that go before it make room first
                    room = []
                    for j in range(i):
                        if self._fits(size):
                            break
                        if j not in self._at and self.steps[j][1] == axis:
                            self._apply(j, True)
                            self._at[j] = (dim["w"], dim["h"], False)
                            room.append(j)
                    # a row back in sight can be too wide with its buttons' words on (given
                    # back while it was away): the other axis' steps fold them. Without it
                    # the categories stayed away once the window had been tiny
                    other = "w" if axis == "h" else "h"
                    for j, (_, ax, _fn) in enumerate(self.steps):
                        if self._over(size, axis) or not self._over(size, other):
                            break
                        if j not in self._at and ax == other:
                            self._apply(j, True)
                            self._at[j] = (dim["w"], dim["h"], False)
                            room.append(j)
                    if self._fits(size):
                        del self._at[i]
                        self._give_back(room, size)
                        continue
                    # no room yet: try it again once the window is as big as it needs
                    # with them out of the way, not on every pixel of a drag. The others
                    # go on: one in another row may fit
                    need = self.need()
                    for j in reversed(room):
                        self._apply(j, False)
                        del self._at[j]
                    self._apply(i, True)
                    self._at[i] = (max(dim["w"], need.width() - 1),
                                   max(dim["h"], need.height() - 1), cross)
        self._retry_all = False
        try:
            need = self.need()
            # (not one that doesn't fit: the steps above would take it somewhere else)
            if keep_as is not None and need.width() <= dim["w"] and need.height() <= dim["h"]:
                self._kept[keep_as] = self.applied()
            return need
        finally:
            self._layouts = self._known = self._again = None
            self._hidden = []

    def compact_count(self) -> int:
        return len(self._at)
