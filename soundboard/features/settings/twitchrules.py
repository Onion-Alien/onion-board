"""The Twitch card's rules (Settings → Remote): a row for each channel point reward and
alert (what it plays, Test, More options), the dialog behind More options (a line to say,
from how many bits) and the chat rules' dialog (who may use each command, the waits,
chat's category, blocked words, chat read aloud).

They edit the control API's own rules (soundboard.control.api.streamapi). What the card
has no control for (a voice's seconds, the reply texts) stays as it was set."""
from __future__ import annotations

import html
import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QSizePolicy, QSpinBox, QWidget)
from shiboken6 import isValid as qt_valid

from soundboard.control.api import streamapi
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.ui.kit import busy
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.cutcombo import CutCombo
from soundboard.ui.kit.controls.elide import ElideLabel
from soundboard.ui.kit.dialogs import modalframe, modals
from soundboard.ui.kit.layout.layouts import take_out, widgets_of
from soundboard.ui.kit.panels.panel import hint_label, icon_button
from soundboard.ui.kit.wheelguard import no_wheel

log = logging.getLogger(__name__)

RANDOM = "*"             # a picker's "A random sound"
CATEGORY = "\ncategory:"  # …and "Random from …": this, then the category's name
PICKER_W = 240
PICKER_MIN = 140         # …in a narrow window
NAME_W, NAME_OK, NAME_MIN = 200, 130, 80   # its widest, fine, and at worst
SMALL = 28               # a row's icon button
GAP = 8
ROW_MIN = 250            # the narrowest a row goes
WORDS_MIN = 120          # less room than this: what else a rule does is in a tooltip only
NEW_CHEER = 100          # bits a new "bigger cheer" starts at
MIN_MAX = 1_000_000

# what a line can fill in, by alert ({tier} and {currency} stay the control API's)
LINE_FIELDS = {"follow": ("user",), "sub": ("user",), "resub": ("user", "months", "message"),
               "gift_sub": ("user", "count"), "cheer": ("user", "amount", "message"),
               "raid": ("user", "count"), "redeem": ("user", "reward", "message")}


def alert_names() -> list[tuple[str, str]]:
    return [("follow", _("Follow")), ("sub", _("Sub")), ("resub", _("Resub")),
            ("gift_sub", _("Gift sub")), ("cheer", _("Cheer (bits)")), ("raid", _("Raid")),
            ("hype_train", _("Hype train"))]


def low_of(rule: dict | None) -> float:
    """The amount a rule starts at."""
    return float((rule or {}).get("min") or 0)


def rule_for(mw, kind: str, reward: str = "", low: float = 0) -> dict | None:
    """The rule for an alert type, or one reward, from `low` up."""
    want = " ".join(reward.split()).casefold()
    return next((r for r in streamapi.alert_rules(mw).get(kind, [])
                 if low_of(r) == low and streamapi.reward_of(r) == want), None)


def picked(rule: dict | None) -> str:
    """What a picker shows for a rule: "" nothing, RANDOM, CATEGORY + its name, or a
    sound's name."""
    rule = rule or {}
    if rule.get("sound"):
        return str(rule["sound"])
    cat = str(rule.get("category") or "")
    return cat if cat in ("", RANDOM) else CATEGORY + cat


def with_pick(rule: dict, value: str) -> dict:
    """`rule` playing what the picker says; the rest of it as it was."""
    out = {k: v for k, v in rule.items() if k not in ("sound", "category")}
    if value.startswith(CATEGORY):
        out["category"] = value[len(CATEGORY):]
    elif value == RANDOM:
        out["category"] = RANDOM
    elif value:
        out["sound"] = value
    return out


def set_rule(mw, kind: str, value: str, reward: str = "", low: float = 0) -> None:
    """A picker's choice. Nothing, with no line or voice either, takes the rule away."""
    was = rule_for(mw, kind, reward, low)
    new = with_pick(was or {"min": low, **({"reward": reward} if reward else {})}, value)
    streamapi.store_rule(mw, kind, new, was)


def extras(rule: dict | None) -> str:
    """What a rule does besides its sound, in a few words for its row."""
    if not rule:
        return ""
    bits = []
    if rule.get("on", True) is False:
        bits.append(_("Off"))
    if rule.get("say"):
        bits.append(_("Says “{line}”", line=rule["say"]))
    if rule.get("voice"):
        bits.append(_("Voice: {name}", name=_voice_name(rule)))
    return " · ".join(bits)


def _voice_name(rule: dict) -> str:
    from engine.dsp import voicefx
    return str(voicefx.shown(str(rule.get("voice") or "")))


# ---------------------------------------------------------------------------- pickers

def picker(name: str) -> QComboBox:
    box = CutCombo(whole_names=True)
    box.setAccessibleName(name)
    box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    box.setMaximumWidth(PICKER_W)
    no_wheel(box)
    return box


def wanted_width(box: QComboBox) -> int:
    """As wide as its longest choice (up to the cap): its own size hint left "A random
    sound" cut off."""
    box.ensurePolished()   # measured in the theme's font
    fm = box.fontMetrics()
    widest = max((fm.horizontalAdvance(box.itemText(j)) for j in range(box.count())), default=0)
    return min(widest + 48, PICKER_W)


def fit_width(box: QComboBox) -> None:
    box.setMinimumWidth(wanted_width(box))


def fill_sounds(box: QComboBox, mw, rule: dict | None) -> None:
    """Every choice for what an alert plays, with the rule's own picked."""
    now = picked(rule)
    names = [m.name for m in mw.cfg.sounds]
    cats = list(mw.cfg.categories)
    box.blockSignals(True)
    box.clear()
    # a line or a voice alone isn't "nothing"
    box.addItem(_("No sound") if rule and (rule.get("say") or rule.get("voice"))
                else _("Nothing"), "")
    box.addItem(_("A random sound"), RANDOM)
    for c in cats:
        box.addItem(_("Random from {category}", category=c), CATEGORY + c)
    if now.startswith(CATEGORY):
        gone = now[len(CATEGORY):]
        if gone.casefold() not in {c.casefold() for c in cats}:
            box.addItem(_("{name} (not found)", name=gone), now)
    elif now and now != RANDOM and now.casefold() not in {n.casefold() for n in names}:
        box.addItem(_("{name} (not found)", name=now), now)
    for n in names:
        box.addItem(n, n)
    box.setCurrentIndex(next((i for i in range(box.count())
                              if str(box.itemData(i)).casefold() == now.casefold()), 0))
    box.blockSignals(False)


def test_alert(mw, parent, kind: str, rule: dict) -> None:
    """Do what a rule says, with a made-up viewer. Says why when it can't."""
    did = streamapi.test_rule(mw, kind, rule)
    usage.used("twitch-rule-tested")
    if did.get("problems"):
        log.info("a %s rule's test had %d problems", kind, len(did["problems"]))
        if (rule.get("say") or rule.get("voice")) and not mw.tabctl.tab_on("voice"):
            why = _("The Voice tab is switched off (Settings > Tabs).")
        else:
            why = _("Couldn't play it: {error}", error=did["problems"][0])
        busy.toast(parent, html.escape(why), "error")


def small(b: QPushButton) -> None:
    """A row's icon button."""
    b.setProperty("tight", True)
    b.setFixedSize(SMALL, SMALL)


def number_box(lo: int, hi: int, value: int, unit: str = "") -> QSpinBox:
    box = QSpinBox()
    box.setObjectName("stepper")
    box.setRange(lo, hi)
    box.setSuffix(unit)
    box.setValue(value)
    box.setFixedHeight(32)
    box.lineEdit().setTextMargins(6, 0, 0, 0)   # (a number box has no room of its own)
    no_wheel(box)
    return box


# ---------------------------------------------------------------------------- the rows

class RuleRows(QObject):
    """A list of alerts (or rewards) in a grid: name, picker, Test, More options, and what
    else it does. A row is (kind, reward, from what amount, its name)."""

    def __init__(self, card: QWidget, mw, grid: QGridLayout, changed: Callable[[], None]):
        super().__init__(card)
        self.card, self.mw, self.grid, self.changed = card, mw, grid, changed
        grid.setHorizontalSpacing(GAP)
        grid.setVerticalSpacing(GAP)
        grid.setColumnStretch(4, 1)
        self.rows: dict[tuple[str, str, float], QComboBox] = {}
        self.tests: dict[tuple[str, str, float], QPushButton] = {}
        self.more: dict[tuple[str, str, float], QPushButton] = {}
        self.words: dict[tuple[str, str, float], ElideLabel] = {}
        self.names: list[QLabel] = []
        self.add_cheer: QPushButton | None = None
        self.dialog: AlertDialog | None = None
        self._shown: list[tuple] = []

    def show_rows(self, rows: list[tuple[str, str, float, str]],
                  blocked: dict[str, QWidget] | None = None) -> None:
        """Show these rows. `blocked`: {kind: what stands in for its picker}."""
        blocked = blocked or {}
        shape = [(*r, r[0] in blocked) for r in rows]
        if shape != self._shown:   # the same rows: only what they're set to
            self._build(rows, blocked)
            self._shown = shape
        else:
            for w in blocked.values():
                w.deleteLater()
        for key in self.rows:
            self._refill(key)

    def _build(self, rows, blocked):
        old = widgets_of(self.grid)
        while self.grid.count():
            take_out(self.grid)
        for gone in old:
            if gone is not None:   # off the card now, not when the deletion comes round
                gone.hide()
                gone.setParent(None)
                gone.deleteLater()
        self.rows, self.tests, self.more, self.words = {}, {}, {}, {}
        self.names, self.add_cheer = [], None
        for i, (kind, reward, low, name) in enumerate(rows):
            label = QLabel(name)
            label.setTextFormat(Qt.TextFormat.PlainText)   # the streamer's own text: no markup
            label.setWordWrap(True)
            self.names.append(label)
            self.grid.addWidget(label, i, 0)
            if kind in blocked:
                self.grid.addWidget(blocked[kind], i, 1, 1, 4)
                continue
            key = (kind, reward, low)
            box = self.rows[key] = picker(name)
            box.activated.connect(lambda _i, k=key: self._chose(k))
            self.grid.addWidget(box, i, 1)
            test = self.tests[key] = icon_button("play", _("Test"))
            test.clicked.connect(lambda _c=False, k=key: self._test(k))
            more = self.more[key] = icon_button("sliders", _("More options"))
            more.clicked.connect(lambda _c=False, k=key, n=name: self.edit(k, n))
            for col, b in ((2, test), (3, more)):
                small(b)
                self.grid.addWidget(b, i, col)
            end = QHBoxLayout()
            end.setContentsMargins(0, 0, 0, 0)
            end.setSpacing(8)
            if kind == "cheer" and low == 0:
                self.add_cheer = icon_button("plus", _("Add one for bigger cheers"))
                small(self.add_cheer)
                self.add_cheer.clicked.connect(self.new_cheer)
                end.addWidget(self.add_cheer)
            words = self.words[key] = ElideLabel()
            words.setObjectName("hint")
            # the room that's left: a long line took the names' and made them wrap
            words.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            end.addWidget(words, 1)
            end.addStretch(0)   # the + stays by the buttons when there's no room for words
            holder = QWidget()
            holder.setObjectName("modalrow")   # see-through on the card
            holder.setLayout(end)
            self.grid.addWidget(holder, i, 4)

    def _refill(self, key):
        rule = rule_for(self.mw, *key)
        fill_sounds(self.rows[key], self.mw, rule)
        self.tests[key].setEnabled(rule is not None)
        text = extras(rule)
        self.words[key].setText(text)
        self.words[key].setToolTip(html.escape(text))
        self.more[key].setToolTip(_("More options") + (f"<br>{html.escape(text)}" if text else ""))

    def _chose(self, key):
        kind, reward, low = key
        set_rule(self.mw, kind, self.rows[key].currentData() or "", reward, low)
        log.info("twitch: %s rule changed", kind)
        usage.used("twitch-rule-saved")
        self.changed()

    def _test(self, key):
        rule = rule_for(self.mw, *key)
        if rule is not None:
            test_alert(self.mw, self.card.window(), key[0], rule)

    def edit(self, key, name: str):
        kind, reward, low = key
        was = rule_for(self.mw, kind, reward, low)
        self._open(kind, name, was or {"min": low, **({"reward": reward} if reward else {})}, was)

    def new_cheer(self):
        top = max((low_of(r) for r in streamapi.alert_rules(self.mw).get("cheer", [])), default=0)
        self._open("cheer", _("Bigger cheers"),
                   {"min": NEW_CHEER if top < NEW_CHEER else min(top * 2, MIN_MAX)}, None)

    def _open(self, kind, name, rule, was):
        self.dialog = AlertDialog(self.card, self.mw, kind, name, rule, was)
        self.dialog.accepted.connect(self._edited)
        self.dialog.removed.connect(lambda: self._removed(kind, name, was))
        self.dialog.finished.connect(self.dialog.deleteLater)
        self.dialog.open()

    def _edited(self):
        if qt_valid(self.card):
            self.changed()


    def _removed(self, kind: str, name: str, was: dict):
        def undo():
            if rule_for(self.mw, kind, str(was.get("reward") or ""), low_of(was)) is None:
                streamapi.store_rule(self.mw, kind, was)
            self._edited()
        if qt_valid(self.card):
            busy.toast(self.card.window(), _("Removed “{name}”.", name=html.escape(name)), "ok",
                       action=(_("Undo"), undo))


def fit_rows(lists: list[RuleRows], room: int) -> None:
    """The lists' names and pickers in the same columns, narrower when `room` is short."""
    names = [x for rows in lists for x in rows.names]
    boxes = [b for rows in lists for b in rows.rows.values()]
    for x in names:
        x.ensurePolished()   # measured in the theme's font
    name_w = min(max((x.fontMetrics().horizontalAdvance(x.text()) + 4 for x in names),
                     default=0), NAME_W)
    box_w = max((wanted_width(b) for b in boxes), default=0)
    # a very narrow card has no room for Test: More options has one too
    tests = room >= NAME_MIN + PICKER_MIN + 3 * SMALL + 4 * GAP
    left = room - name_w - box_w - (3 * SMALL + 4 * GAP if tests else 2 * SMALL + 3 * GAP)
    if left < 0:
        short, least = -left, PICKER_MIN if tests else 0
        for least_name, least_box in ((NAME_OK, box_w), (NAME_OK, PICKER_MIN),
                                      (NAME_MIN, least)):
            cut = min(short, max(name_w - least_name, 0))
            name_w, short = name_w - cut, short - cut
            cut = min(short, max(box_w - least_box, 0))
            box_w, short = box_w - cut, short - cut
    for x in names:
        x.setFixedWidth(name_w)
    for b in boxes:
        b.setFixedWidth(box_w)
    for rows in lists:
        for words in rows.words.values():
            words.setVisible(left >= WORDS_MIN)
        for b in rows.tests.values():
            b.setVisible(tests)


# ---------------------------------------------------------------------------- dialogs

def _form(frame: modalframe.ModalFrame) -> QGridLayout:
    """Names on the left, their controls in one column beside them."""
    rows = QWidget()
    rows.setObjectName("modalrow")
    grid = QGridLayout(rows)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(12)
    grid.setVerticalSpacing(8)
    grid.setColumnStretch(1, 1)
    frame.body.addWidget(rows)
    return grid


def _row(grid: QGridLayout, name: str, w: QWidget, wide: bool = False) -> None:
    i = grid.rowCount()
    label = QLabel(name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setBuddy(w)
    w.setAccessibleName(name)
    grid.addWidget(label, i, 0)
    grid.addWidget(w, i, 1) if wide else grid.addWidget(w, i, 1, Qt.AlignmentFlag.AlignLeft)


def _group(grid: QGridLayout, name: str) -> None:
    label = QLabel(name)
    label.setObjectName("section")
    if grid.count():
        label.setContentsMargins(0, 8, 0, 0)
    grid.addWidget(label, grid.rowCount(), 0, 1, 2)


def _under(grid: QGridLayout, w: QWidget) -> None:
    grid.addWidget(w, grid.rowCount(), 1)


class AlertDialog(modalframe.ModalDialog):
    """More options for one alert or reward: what it plays, a line to say, from how many
    bits. Save writes it over `was` (None: a new one)."""

    removed = Signal()

    def __init__(self, parent, mw, kind: str, name: str, rule: dict, was: dict | None):
        super().__init__(parent, name)
        modals.keep_open(self)   # a typed line isn't lost to a click outside
        self.mw, self.kind, self.rule, self.was = mw, kind, dict(rule), was
        grid = _form(self.frame)
        self.box = picker(_("Plays"))
        fill_sounds(self.box, mw, rule)
        fit_width(self.box)
        _row(grid, _("Plays"), self.box)
        self.line = QLineEdit(str(rule.get("say") or ""))
        self.line.setMaxLength(streamapi.TEXT_MAX)
        self.line.setCursorPosition(0)   # a long line shows its start
        self.line.setPlaceholderText(_("Thanks {user}!", user="{user}")
                                     if kind in LINE_FIELDS else _("Hype train!"))
        _row(grid, _("Says"), self.line, wide=True)
        if kind in LINE_FIELDS:
            _under(grid, hint_label(_("Filled in for you: {fields}", fields="  ".join(
                f"{{{f}}}" for f in LINE_FIELDS[kind]))))
        self.low: QSpinBox | None = None
        if kind == "cheer" or low_of(rule) > 0:
            self.low = number_box(0, MIN_MAX, int(low_of(rule)))
            self.low.setSpecialValueText(_("Any amount"))
            _row(grid, _("From (bits)") if kind == "cheer" else _("From"), self.low)
        self.voice: QCheckBox | None = None
        if rule.get("voice"):   # set with the control API: shown, and it can go
            self.voice = QCheckBox(_("Turns on the voice {name}", name=_voice_name(rule)))
            self.voice.setChecked(True)
            _under(grid, self.voice)
        self.on = QCheckBox(_("On"))
        self.on.setChecked(rule.get("on", True) is not False)
        _under(grid, self.on)
        self.error = hint_label("")
        theme.set_tone(self.error, "error")
        self.error.hide()
        _under(grid, self.error)
        self.btn_test = self.frame.add_button(_("Test"), left=True)
        self.btn_test.clicked.connect(self._test)
        self.btn_remove = None
        if was is not None:
            self.btn_remove = self.frame.add_button(_("Remove"), danger=True, left=True)
            self.btn_remove.setProperty("quiet", True)
            self.btn_remove.clicked.connect(self._remove)
        self.btn_save = self.frame.add_button(_("Save"), primary=True)
        self.btn_save.clicked.connect(self._save)
        self.frame.add_button(_("Cancel")).clicked.connect(self.reject)
        self.box.activated.connect(self._state)
        self.line.textChanged.connect(self._state)
        if self.voice is not None:
            self.voice.toggled.connect(self._state)
        self._state()
        self.focus_first(self.box)

    def draft(self) -> dict:
        """The rule as the dialog has it now."""
        out = with_pick(self.rule, self.box.currentData() or "")
        out.pop("say", None)
        line = " ".join(self.line.text().split())
        if line:
            out["say"] = line
        if self.voice is not None and not self.voice.isChecked():
            out.pop("voice", None)
            out.pop("voice_seconds", None)
        out.pop("on", None)
        if not self.on.isChecked():
            out["on"] = False
        # a part of a bit set with the control API stays, unless the box was changed
        if self.low is not None and self.low.value() != int(low_of(self.rule)):
            out["min"] = float(self.low.value())
        return out

    def _state(self):
        self.btn_test.setEnabled(streamapi.does_something(self.draft()))

    def _test(self):
        test_alert(self.mw, self, self.kind, self.draft())

    def _remove(self):
        streamapi.store_rule(self.mw, self.kind, None, self.was)
        log.info("twitch: %s rule removed", self.kind)
        usage.used("twitch-rule-removed")
        self.accept()
        self.removed.emit()

    def _save(self):
        new = self.draft()
        low = low_of(new)
        other = rule_for(self.mw, self.kind, str(new.get("reward") or ""), low)
        if other is not None and (self.was is None or low != low_of(self.was)):
            self.error.setText(_("There's already one from {amount}.", amount=int(low)))
            self.error.show()
            return
        streamapi.store_rule(self.mw, self.kind, new, self.was)
        log.info("twitch: %s rule saved", self.kind)
        usage.used("twitch-rule-saved")
        self.accept()


def role_names() -> list[tuple[str, str]]:
    return [("everyone", _("Everyone")), ("subs", _("Subs, VIPs and mods")),
            ("vips", _("VIPs and mods")), ("mods", _("Mods")),
            ("broadcaster", _("Only me")), ("off", _("No one"))]


class ChatDialog(modalframe.ModalDialog):
    """The chat rules: who may use each command, how long they wait, what chat may play,
    blocked words, and chat read aloud."""

    def __init__(self, parent, mw):
        super().__init__(parent, _("Chat rules"))
        modals.keep_open(self)
        self.mw = mw
        rules = self.was = streamapi.chat_rules(mw)
        grid = _form(self.frame)
        self.roles: dict[str, QComboBox] = {}
        prefix = str(rules["prefix"])
        _group(grid, _("Who can use what"))
        for cmd in ("sound", "random", "sounds", "say", "voice", "stop", "tts"):
            box = self.roles[cmd] = picker("")
            for role, name in role_names():
                box.addItem(name, role)
            box.setCurrentIndex(max(0, box.findData(rules[cmd])))
            fit_width(box)
            _row(grid, _("Read chat aloud") if cmd == "tts" else prefix + cmd, box)
        self.aloud = hint_label(_("What they type is spoken on your stream."))
        _under(grid, self.aloud)
        _group(grid, _("Limits"))
        self.each = self._seconds(grid, _("Each viewer waits"), "user_cooldown")
        self.all = self._seconds(grid, _("Gap between commands"), "cooldown")
        _under(grid, hint_label(_("Mods don't wait.")))
        self.category = picker("")
        self.category.addItem(_("Any sound"), "")
        for c in mw.cfg.categories:
            self.category.addItem(c, c)
        now = str(rules["category"])
        if now and self.category.findData(now) < 0:
            self.category.addItem(_("{name} (not found)", name=now), now)
        self.category.setCurrentIndex(max(0, self.category.findData(now)))
        fit_width(self.category)
        _row(grid, _("Chat can play"), self.category)
        self.blocked = QLineEdit(", ".join(rules["blocked"]))
        self.blocked.setPlaceholderText(_("word, another word"))
        _row(grid, _("Blocked words"), self.blocked, wide=True)
        _under(grid, hint_label(_("A chat line with one of these does nothing.")))
        self.btn_save = self.frame.add_button(_("Save"), primary=True)
        self.btn_save.clicked.connect(self._save)
        self.frame.add_button(_("Cancel")).clicked.connect(self.reject)
        for cmd in ("say", "tts"):
            self.roles[cmd].currentIndexChanged.connect(self._state)
        self._state()
        self.focus_first(self.roles["sound"])

    def _seconds(self, grid, name: str, key: str) -> QSpinBox:
        lo, hi = streamapi.NUMBERS[key]
        box = number_box(int(lo), int(hi), round(float(self.was[key])), " s")
        _row(grid, name, box)
        return box

    def _state(self):
        spoken = {self.roles[c].currentData() for c in ("say", "tts")}
        theme.set_tone(self.aloud, "warn" if spoken & {"everyone", "subs"} else "")

    def _save(self):
        """Only what was changed: the rest (its half seconds too) stays as it was set."""
        was, new = self.was, {}
        for cmd, box in self.roles.items():
            if box.currentData() != was[cmd]:
                new[cmd] = box.currentData()
        for key, box in (("user_cooldown", self.each), ("cooldown", self.all)):
            if box.value() != round(float(was[key])):
                new[key] = str(box.value())
        if self.category.currentData() != was["category"]:
            new["category"] = self.category.currentData()
        if self.blocked.text() != ", ".join(was["blocked"]):
            new["blocked"] = self.blocked.text()
        if new:
            streamapi.set_chat_rules(self.mw, new)
            log.info("twitch: chat rules changed (%s)", ", ".join(sorted(new)))
            usage.used("twitch-chat-rules-saved")
        self.accept()
