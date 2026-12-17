"""+ More tabs' dropdown: each tab that's switched off as a card (its picture, name,
what it's good for and an Add button), so the extras read as things worth having
rather than a list of lines."""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
                               QVBoxLayout, QWidget, QWidgetAction)

from soundboard.ui.kit import fit
from soundboard.ui.kit import theme
from soundboard.i18n import _
from soundboard.ui.kit import icons
from soundboard.ui.kit.panellabels import beta_tag, section_label

CARD_W = 500   # (wide enough that most blurbs take two lines: the menu stays short)
ICON = 34
GAP = 8   # px between the + More tabs button and its menu, beside it

# what each tab is good for, said to sell it (the tab's own tooltip is the plain one)
PITCH = {
    "autoplay": _("Play sounds on a schedule or after an event."),
    "radio": _("Thousands of live stations from all over the world. Listen yourself, or "
               "send one into the call for everyone."),
    "apps": _("Share Spotify, a video or a game's sound with your friends, kept apart "
              "from your own."),
    "triggers": _("Plays a sound by itself when something shows up in your game: a YOU "
                  "DIED, a kill, a queue popping."),
    "voice": _("Change your voice live: robots, monsters, other languages, or let it "
               "speak what you type."),
    "store": _("Free sounds and voices other players shared and voted on. Add one in a "
               "click, or share your own."),
    "pocket": _("Your pads on your phone: scan a code and tap a pad on the phone to play "
                "it here. Nothing to install on the phone."),
}


# the menu's groups, in order, each with its tabs
GROUPS = (
    (_("More sounds"), ("radio", "apps", "store")),
    (_("Plays by itself"), ("triggers", "autoplay")),
    (_("Voice and phone"), ("voice", "pocket")),
)
BETA = ("store", "autoplay")   # new and still changing: a Beta tag after the name


class Menu(QMenu):
    """The dropdown, opened beside its button on the tab rail (not down over the tabs
    under it), a little clear of it. The button opens it with `pop` on a click: given
    as its menu, Qt kept room for a drop-down arrow and the + sat off centre."""

    def __init__(self, parent=None):
        super().__init__(parent)
        # taller than the screen (long words, a small one): it scrolls, where Qt would
        # start a second column
        self.setStyleSheet("QMenu { menu-scrollable: 1; }")

    def pop(self):
        btn = self.parentWidget()
        assert btn is not None   # made on its button
        self.popup(btn.mapToGlobal(QPoint(0, 0)))   # (placed on show)

    def showEvent(self, ev):
        super().showEvent(ev)
        btn = self.parentWidget()
        if btn is None:
            return
        at = btn.mapToGlobal(QPoint(0, 0))   # its outer side: the right, or mirrored the left
        x = at.x() - GAP - self.width() if btn.isRightToLeft() else at.x() + btn.width() + GAP
        room = fit.screen_room(btn)
        self.move(max(room.left(), min(x, room.right() + 1 - self.width())),
                  max(room.top(), min(at.y(), room.bottom() + 1 - self.height())))


class TabCard(QFrame):
    """One switched-off tab: click anywhere on it (or its Add) to add it."""
    picked = Signal()

    def __init__(self, key: str, name: str, parent=None):
        super().__init__(parent)
        self.setObjectName("tabcard")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedWidth(CARD_W)
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 6, 12, 6)
        h.setSpacing(12)
        pic = QLabel()
        pic.setObjectName("tabcardpic")
        pic.setFixedSize(ICON + 14, ICON + 14)
        pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pm = icons.pixmap(key, int(ICON * self.devicePixelRatio()), theme.T["accent_hi"])
        pm.setDevicePixelRatio(self.devicePixelRatio())
        pic.setPixmap(pm)
        h.addWidget(pic, 0, Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(3)
        words.addStretch(1)
        title = QLabel(name)
        title.setObjectName("tabcardtitle")
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_row.addWidget(title)
        if key in BETA:
            name_row.addWidget(beta_tag(), 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch(1)
        words.addLayout(name_row)
        blurb = QLabel(PITCH.get(key, ""))
        blurb.setObjectName("tabcardblurb")
        blurb.setWordWrap(True)
        words.addWidget(blurb)
        words.addStretch(1)
        h.addLayout(words, 1)
        add = QPushButton(_("Add"))
        add.setObjectName("primary")
        icons.set_icon(add, "plus", "on_accent")
        add.setCursor(Qt.CursorShape.PointingHandCursor)
        add.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        add.clicked.connect(self.picked)
        h.addWidget(add, 0, Qt.AlignmentFlag.AlignVCenter)
        # a wrapped label's height follows its width, which a menu doesn't settle
        # before measuring: both fixed (in the theme's font), so no line is cut off
        for w in (add, blurb):
            w.ensurePolished()
        wide = CARD_W - 24 - (ICON + 14) - 2 * 12 - add.sizeHint().width() - 4
        blurb.setFixedSize(wide, blurb.heightForWidth(wide))

    def mouseReleaseEvent(self, ev):
        if (ev.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(ev.position().toPoint())):
            self.picked.emit()
        super().mouseReleaseEvent(ev)


def _label(menu: QMenu, widget: QWidget):
    """A line of the menu that's only there to read."""
    act = QWidgetAction(menu)
    act.setDefaultWidget(widget)
    act.setEnabled(False)
    menu.addAction(act)


def _group_head(text: str) -> QWidget:
    box = QWidget()
    box.setObjectName("tabcardtop")
    h = QHBoxLayout(box)
    h.setContentsMargins(12, 6, 12, 2)
    h.addWidget(section_label(text))
    return box


def fill(menu: QMenu, tabs: list[tuple[str, str, str]], add, settings):
    """Fill `menu` with a header, a card per (key, name, tip) in `tabs` under its
    group's name (`add(key)` on a pick) and the Settings > Tabs line."""
    menu.clear()
    head = QWidget()
    head.setObjectName("tabcardtop")
    hv = QVBoxLayout(head)
    hv.setContentsMargins(12, 8, 12, 4)
    hv.setSpacing(2)
    t = QLabel(_("Add more to Onion Board"))
    t.setObjectName("tabcardhead")
    hv.addWidget(t)
    sub = QLabel(_("Free, and each one only loads once you add it."))
    sub.setObjectName("tabcardblurb")
    hv.addWidget(sub)
    _label(menu, head)
    groups = [(title, [t for t in tabs if t[0] in keys]) for title, keys in GROUPS]
    groups = [g for g in groups if g[1]]
    for title, some in groups:
        if len(groups) > 1:   # (one group left: nothing to tell apart)
            _label(menu, _group_head(title))
        for key, name, tip in some:
            card = TabCard(key, name)
            act = QWidgetAction(menu)
            act.setDefaultWidget(card)
            act.setText(_("{tab}: {tip}", tab=name, tip=tip))   # screen readers, keyboard
            act.triggered.connect(lambda _c=False, k=key: add(k))
            card.picked.connect(lambda a=act: (a.trigger(), menu.close()))
            menu.addAction(act)
    menu.addSeparator()
    menu.addAction(icons.icon("settings"), _("Choose tabs in Settings"), settings)
