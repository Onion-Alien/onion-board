"""A YouTube card the mouse rests on is looked up ahead (ytfetch.look_ahead), so its Play
or Add starts sooner: the web search's cards and the Community tab's links."""
from __future__ import annotations

import threading
from functools import partial

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget

from soundboard.online.network import netlog, quality
from soundboard.online.youtube import ytdl

REST_MS = 350   # passing over a card on the way to another one looks nothing up


def hover(card: QWidget, on: bool, link: str) -> None:
    """The mouse is on `card` (or left it, or there's nothing to look up)."""
    timer = card.findChild(QTimer, "lookahead")
    if not on:
        if timer is not None:
            timer.stop()
        return
    if timer is None:
        timer = QTimer(card)
        timer.setObjectName("lookahead")
        timer.setSingleShot(True)
        timer.setInterval(REST_MS)
        timer.timeout.connect(partial(_start, link))
    timer.start()


def _start(link: str) -> None:
    url = ytdl.as_link(link)
    # Settings > Data & quality: nothing extra from the web
    if not quality.current.web_extras or not url or ytdl.quick_result(url) is None:
        return
    netlog.cause(ytdl.FEATURE, "You rested the mouse on a YouTube card: looking it up")
    threading.Thread(target=ytdl.look_ahead, args=(url,), daemon=True,
                     name="link-ahead").start()
