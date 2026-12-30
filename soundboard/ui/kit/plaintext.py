"""Text from outside the app (web titles, channel and station names, names in imported
boards, backups and packs) shown as exactly what it says.

Qt reads label, tooltip and message-box text that looks like HTML as HTML (AutoText).
A name like `<img src=//host/a.png>` then has Windows open \\\\host\\a.png over the
network, the proxy, Tor and Offline mode notwithstanding, and markup can garble or
spoof the text around it. Every name that reaches one goes through here (a QLabel of
its own: setTextFormat(Qt.TextFormat.PlainText) instead)."""
from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter


def isolated(text: str) -> str:
    """Text in another script kept apart from the words around it, and read its own way:
    in a right-to-left line "Boo!" came out as "!Boo", and an Arabic name turned a whole
    left-to-right line around."""
    return f"\u2068{text}\u2069"


def painted(p: QPainter, text: str) -> str:
    """`text`, a name, as painter `p` should write it: read its own way in a right-to-left
    app, `text` itself in any other."""
    return isolated(text) if p.layoutDirection() == Qt.LayoutDirection.RightToLeft else text


def plain_tip(text: str) -> str:
    """`text` as rich text that says exactly `text` (a tooltip or QMessageBox.question
    has no plain-text switch): escaped, in a paragraph, its line breaks kept."""
    return f"<p>{html.escape(text).replace(chr(10), '<br>')}</p>" if text else ""
