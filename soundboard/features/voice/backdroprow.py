"""The voice changer's Background card (voicefx.builtin.Background) and its pop-up.

A row per built-in sound (rain, wind...) with its level and a "Speed and pitch"
button; under them the sounds picked from your board, each with the same; then
"Only while I talk". The button opens `TweakPopup`, a small Live controls for that
one sound: speed, pitch, bass, muffle, reverb and a few places it can seem to be.

The levels are the effect's own numbers; the pop-ups' settings and the board sounds
are its other settings ("tweaks", "sounds": voicefx.backdrop), which the voice
changer's spec carries the same way, so saved voices keep them.
"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QMargins, QPoint, Qt, Signal
from PySide6.QtWidgets import (QApplication, QGridLayout, QHBoxLayout, QLabel, QMenu, QPushButton,
                               QVBoxLayout, QWidget)

from engine.dsp import voicefx
from soundboard.i18n import _
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs.modalframe import InfoCard, ModalFrame
from soundboard.ui.kit.panels.panel import Flow, hint_label, light_reset, reset_button
from soundboard.ui.kit.plaintext import plain_tip
from soundboard.features.voice.effects.voicefxpanel import EffectRow, ParamSlider
from engine.dsp.voicefx import Param, backdrop

VAL_W = 52
GAP = 10


def _row_slider(q: Param, value: float, name_w: int, centred: bool = False) -> ParamSlider:
    """A one-line slider (name | track | value) with a fixed name column, so the rows
    line up (like Live controls')."""
    s = ParamSlider(q, value, centred=centred)
    h = s.layout()
    assert h is not None   # name, slider, value
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(GAP)
    assert isinstance(s.name, QLabel) and isinstance(s.val, QLabel)   # (compact: real labels)
    s.name.setFixedWidth(name_w)
    s.val.setObjectName("")
    s.val.setFixedWidth(VAL_W)
    return s


def place_names() -> dict[str, str]:
    return {"Far away": _("Far away"), "Next room": _("Next room"),
            "Through a wall": _("Through a wall"), "Outside": _("Outside"),
            "Bass boosted": _("Bass boosted")}


def tweak_labels() -> dict[str, str]:
    return {"speed": _("Speed"), "pitch": _("Pitch"), "bass": _("Bass"),
            "muffle": _("Muffle"), "reverb": _("Reverb")}


def frame_padding(frame: ModalFrame) -> int:
    """The room left and right of what's in a frame's body."""
    lay = frame.layout()
    out = lay.contentsMargins() if lay is not None else QMargins()
    body = frame.body.contentsMargins()
    return out.left() + out.right() + body.left() + body.right()


def shadow_room(card: InfoCard) -> QMargins:
    """The room round a card's panel for its shadow: the panel's edges, not the
    window's, go next to what opened it."""
    lay = card.layout()
    return lay.contentsMargins() if lay is not None else QMargins()


TWEAK_W = 400   # the tweak card's panel


class TweakPopup(InfoCard):
    """Speed, pitch, bass, muffle and reverb for one background sound, over the card
    beside its button. `changed(key, tweaks)` on every move; a click outside or
    Escape closes it."""
    changed = Signal(str, dict)

    def __init__(self, parent: QWidget):
        # the shared pop-up card (no mascot: a small tool by its button); the sound's
        # name is the heading (open_for)
        super().__init__("", _("Background"), mascot="", button="", width=TWEAK_W,
                         parent=parent)
        fit.watch(self)
        self.key = ""
        self.title = self.heading
        v = self.frame.body
        v.setSpacing(8)
        labels = tweak_labels()
        w = max(self.fontMetrics().horizontalAdvance(t) for t in labels.values()) + 6
        self.sliders: dict[str, ParamSlider] = {}
        for q in backdrop.TWEAKS:
            q = Param(q.key, labels[q.key], q.lo, q.hi, q.default, q.unit, q.step)
            s = _row_slider(q, q.default, w, centred=q.key in ("speed", "pitch", "bass"))
            s.changed.connect(self._moved)
            self.sliders[q.key] = s
            v.addWidget(s)
        # where it seems to be: the places as the app's own buttons, wrapping; then
        # back to as it was (only when something's changed)
        v.addSpacing(6)
        places = QWidget()
        places.setObjectName("effectchips")
        flow = Flow(places, gap=6)
        for name, shown in place_names().items():
            b = QPushButton(shown)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _on=False, n=name: self._place(n))
            flow.addWidget(b)
        self.btn_reset = reset_button(_("Back to 1x, no pitch change and no effects"))
        self.btn_reset.clicked.connect(lambda: self._apply(backdrop.neutral_tweaks()))
        light_reset(self.btn_reset, True)   # (shown only while there's a change)
        flow.addWidget(self.btn_reset)
        v.addWidget(places)
        self._places = (places, flow)

    def tweaks(self) -> dict:
        return {k: s.value() for k, s in self.sliders.items()}

    def _apply(self, t: dict):
        for k, s in self.sliders.items():
            s.blockSignals(True)
            s.set_value(t.get(k, s.q.default))
            s.blockSignals(False)
        self._moved()

    def _place(self, name: str):
        """A place: where it seems to be (bass, muffle, reverb); speed and pitch stay."""
        self._apply({**self.tweaks(), **backdrop.PLACES[name]})

    def _moved(self):
        self.btn_reset.setVisible(not backdrop.is_neutral(self.tweaks()))
        if self.key:
            self.changed.emit(self.key, self.tweaks())

    def open_for(self, key: str, title: str, tweaks: dict | None, under: QWidget):
        self.key = ""   # loading: no changed()
        self.title.setText(title)
        self.setAccessibleName(title)
        self._apply(backdrop.clean_tweaks(tweaks))
        self.key = key
        places, flow = self._places   # (a Flow's height follows its width: fix it)
        places.setMinimumHeight(flow.heightForWidth(TWEAK_W - frame_padding(self.frame)))
        self.adjustSize()
        # the panel's edges (not the shadow's room round it) go by the button
        m = shadow_room(self)
        pos = under.mapToGlobal(QPoint(0, under.height() + 4))
        screen = fit.screen_room(QApplication.screenAt(pos), under)
        x = min(max(screen.left(), pos.x() + under.width() - self.width() + m.right()),
                screen.right() - self.width() + 1)
        y = pos.y() - m.top()
        if y + self.height() > screen.bottom():
            y = under.mapToGlobal(QPoint(0, 0)).y() - self.height() + m.bottom() - 4
        self.move(x, max(screen.top(), y))
        self.show()


class BackdropRow(EffectRow):
    """The Background card. `sounds()` lists the board's sounds as [(id, name,
    categories)] for "Add a sound from my board"."""

    def __init__(self, cls, cfg: dict, sounds: Callable[[], list] = list):
        self._sounds = sounds
        super().__init__(cls, cfg)

    # ------------------------------------------------------------- building
    def _fill(self, grid: QGridLayout, cfg: dict):
        extra = backdrop.clean_extra(cfg)
        self.tweaks: dict[str, dict] = dict(extra.get("tweaks", {}))
        self.picked: list[dict] = [dict(d) for d in extra.get("sounds", [])]
        self.pop: TweakPopup | None = None
        self.tweak_buttons: dict[str, QPushButton] = {}
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        levels = [q for q in self.cls.params if q.key in backdrop.LAYERS]
        fm = self.fontMetrics()
        self.name_w = max(fm.horizontalAdvance(voicefx.shown(q.label)) for q in levels) + 8
        for q in levels:
            s = _row_slider(q, cfg.get(q.key, q.default), self.name_w)
            s.changed.connect(self._slid)
            self.sliders.append(s)
            box.addLayout(self._with_button(s, q.key, voicefx.shown(q.label)))
        mine = hint_label(_("From my board"))
        mine.setObjectName("fxparam")
        box.addSpacing(4)
        box.addWidget(mine)
        self.mine_box = QVBoxLayout()
        self.mine_box.setContentsMargins(0, 0, 0, 0)
        self.mine_box.setSpacing(6)
        self._mine_rows: list[QWidget] = []
        box.addLayout(self.mine_box)
        self.btn_add = QPushButton(_("Add a sound from my board"))
        self.btn_add.setProperty("quiet", True)
        icons.set_icon(self.btn_add, "plus", size=14)
        self.btn_add.clicked.connect(self._add_menu)
        add_row = QHBoxLayout()
        add_row.addWidget(self.btn_add)
        add_row.addStretch(1)
        box.addLayout(add_row)
        talk = next(q for q in self.cls.params if q.key == "talk")
        s = ParamSlider(talk, cfg.get(talk.key, talk.default), compact=False)
        s.changed.connect(self._slid)
        self.sliders.append(s)
        box.addWidget(s)
        holder = QWidget()
        holder.setLayout(box)
        grid.addWidget(holder, 0, 0)
        grid.setColumnStretch(0, 1)
        self._fill_mine()

    def _with_button(self, s: ParamSlider, key: str, title: str,
                     remove: Callable[[], None] | None = None) -> QHBoxLayout:
        h = QHBoxLayout()
        h.setSpacing(8)
        h.addWidget(s, 1)
        b = QPushButton(_("Speed and pitch"))
        b.setObjectName("small")
        b.setCheckable(True)    # lit while that sound's speed, pitch or sound is changed
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        # a sound's name (from a video title, a pack or a backup) is shown as it is
        b.setToolTip(plain_tip(_("Speed, pitch, bass and where “{sound}” seems to be",
                                 sound=title)))
        b.clicked.connect(lambda _on=False, k=key, t=title, btn=b: self._open_pop(k, t, btn))
        self.tweak_buttons[key] = b
        h.addWidget(b)
        if remove is not None:
            x = QPushButton()
            x.setProperty("quiet", True)
            tip = _("Take “{sound}” out of the background", sound=title)
            x.setToolTip(plain_tip(tip))
            x.setAccessibleName(tip)
            icons.close_button(x, 24)   # a fixed 24 px square (a dense row's size)
            x.clicked.connect(remove)
            h.addWidget(x)
        else:   # the ✕'s room, so every row's slider and value line up
            h.addSpacing(24 + h.spacing())
        self._light(key)
        return h

    def _fill_mine(self):
        """The board sounds' rows, built again from self.picked."""
        for w in self._mine_rows:      # each row is one widget: no layout walking
            self.mine_box.removeWidget(w)
            w.deleteLater()
        self._mine_rows = []
        for k in [k for k in self.tweak_buttons if k.startswith("sound:")]:
            del self.tweak_buttons[k]
        names = {sid: name for sid, name, _cats in self._list()}
        fm = self.fontMetrics()
        for d in self.picked:
            sid = d["id"]
            name = names.get(sid) or _("Sound not found")
            q = Param("level", fm.elidedText(name, Qt.TextElideMode.ElideRight, self.name_w - 4),
                      0, 1, 0.5)
            s = _row_slider(q, d.get("level", 0.5), self.name_w)
            assert isinstance(s.name, QLabel)
            s.name.setTextFormat(Qt.TextFormat.PlainText)
            s.setToolTip(plain_tip(name))
            s.changed.connect(lambda sl=s, i=sid: self._level(i, sl.value()))
            row = QWidget()
            lay = self._with_button(s, "sound:" + sid, name,
                                    remove=lambda _on=False, i=sid: self._remove(i))
            lay.setContentsMargins(0, 0, 0, 0)
            row.setLayout(lay)
            self.mine_box.addWidget(row)
            self._mine_rows.append(row)
        self.btn_add.setVisible(len(self.picked) < backdrop.MAX_SOUNDS)

    def _list(self) -> list:
        try:
            return list(self._sounds() or [])
        except Exception:  # noqa: BLE001 - no board yet: nothing to pick
            return []

    # ------------------------------------------------------------- actions
    def _light(self, key: str):
        b = self.tweak_buttons.get(key)
        if b is not None:
            b.setChecked(not backdrop.is_neutral(self._tweaks_of(key)))

    def _tweaks_of(self, key: str) -> dict:
        if key.startswith("sound:"):
            sid = key[len("sound:"):]
            return next((d.get("tweaks", {}) for d in self.picked if d["id"] == sid), {})
        return self.tweaks.get(key, {})

    def _open_pop(self, key: str, title: str, btn: QPushButton):
        self._light(key)   # the click toggled it: it shows "changed", not "open"
        if self.pop is None:
            self.pop = TweakPopup(self.window())
            self.pop.changed.connect(self._tweaked)
        self.pop.open_for(key, title, self._tweaks_of(key), btn)

    def _tweaked(self, key: str, t: dict):
        keep = {} if backdrop.is_neutral(t) else backdrop.clean_tweaks(t)
        if key.startswith("sound:"):
            sid = key[len("sound:"):]
            for d in self.picked:
                if d["id"] == sid:
                    if keep:
                        d["tweaks"] = keep
                    else:
                        d.pop("tweaks", None)
        elif keep:
            self.tweaks[key] = keep
        else:
            self.tweaks.pop(key, None)
        self._light(key)
        self._slid()

    def _level(self, sid: str, v: float):
        for d in self.picked:
            if d["id"] == sid:
                d["level"] = v
        self._slid()

    def _remove(self, sid: str):
        self.picked = [d for d in self.picked if d["id"] != sid]
        self._fill_mine()
        self._slid()
        self.reshaped.emit()

    def _add(self, sid: str):
        if len(self.picked) >= backdrop.MAX_SOUNDS or any(d["id"] == sid for d in self.picked):
            return
        self.picked.append({"id": sid, "level": 0.5})
        self._fill_mine()
        self._slid()
        self.reshaped.emit()

    def _add_menu(self):
        m = self.add_menu()
        m.exec(self.btn_add.mapToGlobal(QPoint(0, self.btn_add.height())))
        m.deleteLater()

    def add_menu(self) -> QMenu:
        """The board's sounds to pick from (by category when it has them)."""
        m = QMenu(self)
        picked = {d["id"] for d in self.picked}
        sounds = [(sid, name, cats) for sid, name, cats in self._list() if sid not in picked]
        if not sounds:
            a = m.addAction(_("No sounds on your board yet") if not self._list()
                            else _("Every sound is in already"))
            a.setEnabled(False)
        else:
            cats = sorted({c for _s, _n, cs in sounds for c in cs}, key=str.casefold)
            if cats:
                for c in cats:
                    sub = m.addMenu(c)
                    for sid, name, cs in sorted(sounds, key=lambda s: s[1].casefold()):
                        if c in cs:
                            sub.addAction(name, lambda i=sid: self._add(i))
                rest = [s for s in sounds if not s[2]]
                if rest:
                    sub = m.addMenu(_("Not in a category"))
                    for sid, name, _c in sorted(rest, key=lambda s: s[1].casefold()):
                        sub.addAction(name, lambda i=sid: self._add(i))
            else:
                for sid, name, _c in sorted(sounds, key=lambda s: s[1].casefold()):
                    m.addAction(name, lambda i=sid: self._add(i))
        return m

    # ------------------------------------------------------------- state
    def is_changed(self) -> bool:
        if self._pending is not None:   # (its settings aren't made yet)
            return False
        return super().is_changed() or bool(self.tweaks or self.picked)

    def state(self) -> dict:
        d = super().state()
        if self.tweaks:
            d["tweaks"] = {k: dict(v) for k, v in self.tweaks.items()}
        if self.picked:
            d["sounds"] = [dict(p) for p in self.picked]
        return d

    def load(self, cfg: dict | None):
        extra = backdrop.clean_extra(cfg or {})
        self.tweaks = dict(extra.get("tweaks", {}))
        self.picked = [dict(d) for d in extra.get("sounds", [])]
        super().load(cfg)
        for k in list(self.tweak_buttons):
            self._light(k)
        self._fill_mine()

    def refresh_names(self):
        """The board changed (a sound renamed or deleted): its row's name again."""
        self._fill_mine()
