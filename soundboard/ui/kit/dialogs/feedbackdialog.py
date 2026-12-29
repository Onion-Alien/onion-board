"""*Send feedback*: "What would you improve?" with a few picks, a box to say more, and an
optional line for how to reply. Sent from here (messagedialog.py), then a thank you with the
Discord.

Some picks open a few follow-up ticks under them (More sounds > Memes, ...). The picks also go
out with the anonymous usage count while that's on (usage.improve: names from fixed lists, a
one-off random tag, never this PC's ID); the words only go in the message.

It's a small modal on the shared frame (kit/modalframe.py). Bun sits in its header by the
heading taking notes (ui/bun/pictures/notebun.py): each tick and each letter typed, he writes a bit
more in his notebook; once it's sent he shuts it, bows and a heart floats up."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QLabel, QVBoxLayout, QWidget

from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.ui.bun.pictures.notebun import LETTER, LINE, NoteBunny
from soundboard.ui.kit.dialogs.messagedialog import MessageDialog, opened
from soundboard.ui.kit.dialogs.modalframe import MASCOT
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.layout.steadyscroll import sided


def picks() -> list[tuple[str, str]]:
    """(usage.IMPROVE name, what the box says), in the box's order.
    (IMPROVE's `other` is what older versions send: the text box took its place.)"""
    return [("sounds", _("More sounds and packs")),
            ("setup", _("Easier to set up")),
            ("voice-chat", _("Others hearing my sounds in games and calls")),
            ("voice-changer", _("The voice changer")),
            ("speed", _("Faster, lighter on my PC")),
            ("looks", _("How it looks")),
            ("bugs", _("Fewer bugs"))]


def follow_ups() -> dict[str, list[tuple[str, str]]]:
    """What opens under a pick when it's ticked: (usage.IMPROVE_MORE name, text)."""
    return {
        "sounds": [("memes", _("Memes")), ("music", _("Music")),
                   ("game", _("Game sounds")), ("reactions", _("Reactions")),
                   ("voice-lines", _("Voice lines"))],
        "setup": [("others-hear-me", _("Getting others to hear me")),
                  ("pick-mic", _("Picking my mic and headphones")),
                  ("hotkeys", _("Setting up hotkeys")),
                  ("install", _("Installing it"))],
        "voice-chat": [("discord", _("Discord")), ("in-game", _("In-game voice chat")),
                       ("calls", _("Zoom, Teams or a browser call")),
                       ("streaming", _("Streaming (OBS)"))],
        "voice-changer": [("more-voices", _("More voices")),
                          ("more-real", _("Sounds more real")),
                          ("less-delay", _("Less delay")),
                          ("ai-voices", _("AI voices"))],
        "speed": [("starts-slow", _("Starts slowly")),
                  ("heavy", _("Uses a lot of my PC")),
                  ("lags-games", _("Lags my games")),
                  ("stutters", _("Sounds stutter"))],
        "looks": [("crowded", _("Too crowded")), ("hard-to-find", _("Hard to find things")),
                  ("themes", _("More themes")), ("text-size", _("Text too small"))],
    }


class FeedbackDialog(MessageDialog):
    def __init__(self, cfg, parent=None):
        # modal like every card (ModalDialog): a click on the page behind it went through
        # and did things there (opened the browser, switched tabs) with the box still open.
        # It doesn't stop the sounds: what plays keeps playing, hotkeys still work
        super().__init__(cfg, parent, _("What would you improve?"))
        self.setWindowTitle(_("Send feedback"))
        f = self.frame
        self.hint.setText(_("Tick all that fit, or just type."))
        self.hint.setVisible(True)
        # Bun in the mascot's place (the header's first item), as tall as a card's
        # mascot, taking notes; the body's words start past him, on the title's line
        self.bun = NoteBunny(height=MASCOT)
        f.set_picture(self.bun)
        self.pages.addWidget(self._ask_page())
        self.pages.addWidget(self._words(_(
            "We read every one. Want to talk about it, or see what's coming next? Come say hi "
            "on our Discord.")))
        f.add_widget(self.pages)
        self.focus_first(self.send_btn)

    # ------------------------------------------------------------------ the form
    def _ask_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        self.boxes: dict[str, QCheckBox] = {}
        self.more: dict[str, QWidget] = {}        # what opens under a ticked pick
        self.sub_boxes: dict[str, QCheckBox] = {}   # "sounds/memes"
        more = follow_ups()
        for key, text in picks():
            box = self.boxes[key] = QCheckBox(text)
            box.toggled.connect(self._changed)
            box.clicked.connect(self._noted)
            v.addWidget(box)
            subs = more.get(key, [])
            if not subs:
                continue
            panel = self.more[key] = QWidget()
            pv = QVBoxLayout(panel)
            pv.setContentsMargins(sided(panel, 26, 0, 0, 6))   # under the pick's text
            pv.setSpacing(2)
            for sub, sub_text in subs:
                sb = self.sub_boxes[f"{key}/{sub}"] = QCheckBox(sub_text)
                sb.clicked.connect(self._noted)
                pv.addWidget(sb)
            panel.setVisible(False)
            v.addWidget(panel)
        v.addSpacing(6)
        v.addWidget(self._text_box(_("Tell us more: an idea, a sound you miss, what annoys you…")))
        self.text.textChanged.connect(lambda: self.bun.write(LETTER))
        v.addWidget(self._contact_line())
        v.addWidget(self._error_line())
        # the footer: Send and Cancel bottom-right, the main one first; who sees it said
        # beside it, where people decide
        self.send_btn = self.frame.add_button(_("Send"), primary=True)
        self.send_btn.clicked.connect(self.send)
        self.cancel_btn = self.frame.add_button(_("Cancel"))
        self.cancel_btn.clicked.connect(self.reject)
        self.shield = QLabel()
        icons.set_label_icon(self.shield, "shield", size=14)
        self.anon_note = QLabel(_("Anonymous: not linked to you or this PC."))
        self.anon_note.setObjectName("muted")
        foot = self.frame.footer
        foot.insertWidget(0, self.shield, 0, Qt.AlignmentFlag.AlignVCenter)
        foot.insertWidget(1, self.anon_note, 0, Qt.AlignmentFlag.AlignVCenter)
        # (with a way to reply typed in, it isn't)
        self.contact.textChanged.connect(self._sync_note)
        self.text.textChanged.connect(self._changed)
        self._changed()
        return w

    def _sync_note(self, contact: str):
        for w in (self.shield, self.anon_note):
            w.setVisible(not contact.strip())

    def _noted(self, *_args):
        self.bun.write(LINE)

    def chosen(self) -> list[str]:
        """The ticked picks, and the ticked follow-ups of those ("sounds/memes")."""
        top = [k for k, b in self.boxes.items() if b.isChecked()]
        subs = [k for k, b in self.sub_boxes.items()
                if b.isChecked() and k.split("/", 1)[0] in top]
        return top + subs

    def _changed(self, *_args):
        moved = False
        for key, panel in self.more.items():
            on = self.boxes[key].isChecked()
            if on == panel.isHidden():
                panel.setVisible(on)
                moved = True
        if moved:
            # Settle the follow-ups and resize during the checkbox change.
            self._fit_height()
        self.send_btn.setEnabled(bool(self.text.toPlainText().strip())
                                 or any(b.isChecked() for b in self.boxes.values()))

    def send(self):
        if self.send_btn.isEnabled():
            self._post(self.send_btn, "feedback", picks=self.chosen())

    def _thanks(self):
        usage.improve(self.cfg, self.chosen())   # (the count's own copy of the picks)
        self.bun.finish()
        self._show_thanks(_("Thanks, that helps!"))
        self._thanks_done()


def ask(cfg, parent=None) -> FeedbackDialog:
    """Show the box (modal, not waited on: what plays keeps playing). Returns it, for tests."""
    return opened(FeedbackDialog(cfg, parent))
