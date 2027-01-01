"""Computer voices to download, on the AI voices card's Computer voices section.

`ComputerVoices` sits under the voice server cards: a card per voice you downloaded
(click: it reads your typed lines, as a server's card does; right-click: Hear it,
Remove), then a *Download voices* card that opens `CatalogWindow`, the list of voices
there are to download (soundboard.speech.voices.voicecatalog): a search, a language filter,
and a row per voice with Hear it and Download / Remove.

The voices (Piper's and Kokoro's, in one list) are read by the AI voices add-on's
reader (soundboard.speech.voices.piper). Without the add-on the list still shows and Hear it
works; Download says it needs AI voices, with the card's own Get / Install button
beside it. An add-on from before Kokoro reads the Piper voices but not Kokoro's: their
rows say so, with Update AI voices.
"""
from __future__ import annotations

import html
import logging
import threading

from PySide6.QtCore import QLocale, QObject, QSize, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (QComboBox, QDialog, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QMenu, QPushButton, QScrollArea, QVBoxLayout,
                               QWidget)

from soundboard.core.community import achievements
from soundboard.core.diagnostics import errors
from soundboard.core.upkeep import updates
from soundboard.core.reports import usage
from soundboard.i18n import _, ngettext
from soundboard.online.network import net
from soundboard.speech.voices import voicecatalog as vc
from soundboard.ui.kit import busy
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.plaintext import isolated
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.visuals.meters import LoadingBar
from soundboard.ui.kit.panels.panel import hint_label, icon_button, icon_label
from soundboard.features.voice.ai.aivoicecards import ServerTile
from soundboard.features.voice.presets.voicetiles import TILE_ART, VoiceTile

log = logging.getLogger(__name__)

ALL, DOWNLOADED = "", "downloaded"
SAMPLE_ID = "__computer_voice_sample"


def quality_words(q: str) -> str:
    return {"high": _("High quality"), "medium": _("Medium quality"),
            "low": _("Low quality"), "x_low": _("Lowest quality")}.get(q, q)


# a language's own name without a country (Qt names the bare code after one country)
PLAIN = {"en": "English", "es": "Español"}


def _cap(name: str) -> str:
    return name[:1].upper() + name[1:]


def language_label(code: str, regions: bool = False) -> str:
    """A language's name in its own words, as the app's language list shows them
    ("Deutsch", "Español de México"); a bare code ("en") without a country. With
    `regions` (it has voices from more than one country) a name that doesn't say which
    gets its country: "Nederlands (Nederland)" beside "Vlaams"."""
    base = code.split("-")[0]
    plain = PLAIN.get(base) or _cap(QLocale(base).nativeLanguageName()) or base
    if code == base:
        return plain
    loc = QLocale(code.replace("-", "_"))
    name = _cap(loc.nativeLanguageName()) or plain
    where = loc.nativeTerritoryName()
    if regions and where and name.casefold() == plain.casefold():
        return f"{name} ({where})"
    return name


def size_mb(n: int) -> str:
    return f"{max(1, round(n / 1e6))}"


def can_read(module, engine: str = "piper") -> bool:
    """Whether the AI voices add-on `module` can read `engine`'s voices now."""
    from soundboard.speech.voices import piper
    if module is None or not module.installed:
        return False
    return piper.can_read_kokoro(module) if engine == "kokoro" else piper.can_read(module)


def engine_of(key: str) -> str:
    return "kokoro" if key.startswith(vc.KOKORO) else "piper"


class VoiceRow(QFrame):
    """One voice in the list: its name and what it is, Hear it, Download / Remove."""

    def __init__(self, v: vc.Voice, lang: str):
        super().__init__()
        self.v = v
        self.setObjectName("voicebox")
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 8, 8, 8)
        h.setSpacing(8)
        # Hear it first: one column of them down the list, whatever the button at the
        # end says
        self.b_hear = icon_button("headphones", _("Hear it (in your headphones only)"))
        self.b_hear.setFixedSize(28, 28)
        h.addWidget(self.b_hear, 0, Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.name = QLabel(v.name)
        self.name.setObjectName("section")
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        words.addWidget(self.name)
        self.lang = hint_label(isolated(lang))
        self.lang.setTextFormat(Qt.TextFormat.PlainText)
        words.addWidget(self.lang)
        self.about = hint_label("")
        self.about.setTextFormat(Qt.TextFormat.PlainText)
        self._about()
        words.addWidget(self.about)
        self.error = hint_label("")
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        theme.set_tone(self.error, "error")
        self.error.hide()
        words.addWidget(self.error)
        h.addLayout(words, 1)
        self.done = icon_label("check", _("Downloaded"), "ok_text")
        self.done.setAccessibleName(_("Downloaded"))
        h.addWidget(self.done, 0, Qt.AlignmentFlag.AlignVCenter)
        self.b_get = QPushButton(_("Download"))
        icons.set_icon(self.b_get, "download")
        h.addWidget(self.b_get, 0, Qt.AlignmentFlag.AlignVCenter)
        self.b_remove = QPushButton(_("Remove"))
        self.b_remove.setObjectName("danger")
        self.b_remove.setProperty("quiet", True)
        h.addWidget(self.b_remove, 0, Qt.AlignmentFlag.AlignVCenter)
        self.search_text = (f"{v.name} {lang} {v.language} {v.language_name} {v.country} "
                            f"{v.engine}").lower()

    def _about(self):
        v = self.v
        size = size_mb(vc.download_size(v))
        if v.engine == "kokoro":
            text = _("{quality} · Kokoro · {size} MB · {licence}",
                     quality=quality_words(v.quality), size=size, licence=v.licence)
        else:
            text = _("{quality} · {size} MB · {licence}", quality=quality_words(v.quality),
                     size=size, licence=v.licence)
        self.about.setText(text)

    def show_state(self, downloaded: bool, percent: int | None, can_get: bool, why_not: str,
                   error: str):
        """Downloaded (Remove), downloading (its percentage), or there to get."""
        self.done.setVisible(downloaded)
        self.b_remove.setVisible(downloaded)
        self.b_get.setVisible(not downloaded)
        busy.set_busy(self.b_get, percent is not None)
        self.b_get.setText(_("Downloading… {percent}%", percent=percent) if percent is not None
                           else _("Download"))
        self.b_get.setEnabled(can_get and percent is None)
        if percent is None:
            self._about()     # a first Kokoro voice brings the model: the rest are small
        size = vc.download_size(self.v)
        if not can_get:
            tip = why_not
        elif size > self.v.size:
            tip = _("About {size} MB the first time: the Kokoro model all its voices "
                    "share comes with it. From this project's GitHub page",
                    size=size_mb(size))
        else:
            tip = _("About {size} MB, from this project's GitHub page", size=size_mb(size))
        self.b_get.setToolTip(tip)
        self.error.setText(error)
        self.error.setVisible(bool(error))


class CatalogWindow(QDialog):
    """The voices there are to download (modeless: sounds and hotkeys keep working)."""

    def __init__(self, owner: ComputerVoices):
        super().__init__(owner.window())
        self.owner = owner
        self.setWindowTitle(_("Download computer voices"))
        self.setMaximumWidth(620)
        self.setMinimumWidth(460)
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 18, 18, 18)
        v.setSpacing(12)
        title = QLabel(_("Download computer voices"))
        title.setObjectName("helptitle")
        v.addWidget(title)
        v.addWidget(hint_label(_("Free voices that read out what you type, in many "
                                 "languages. Once downloaded, they run on your PC.")))

        # no AI voices add-on (or an old one): the list still shows; this says why
        # Download can't be pressed, with the card's own Get / Install beside it
        self.needs = QFrame()
        self.needs.setObjectName("voicebox")
        nh = QHBoxLayout(self.needs)
        nh.setContentsMargins(12, 8, 8, 8)
        nh.setSpacing(8)
        nh.addWidget(icon_label("warn", color="warn_text"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.needs_words = hint_label("")
        nh.addWidget(self.needs_words, 1)
        self.b_addon = QPushButton()
        icons.set_icon(self.b_addon, "plus")
        self.b_addon.clicked.connect(self._get_addon)
        nh.addWidget(self.b_addon, 0, Qt.AlignmentFlag.AlignVCenter)
        v.addWidget(self.needs)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText(_("Search voices"))
        self.search.setAccessibleName(_("Search voices"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icons.icon("search", "muted"),
                              QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(lambda _t: self._filter())
        row.addWidget(self.search, 1)
        self.langs = QComboBox()
        self.langs.setAccessibleName(_("Language"))
        self.langs.setMaximumWidth(260)
        self.langs.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.langs.setMinimumContentsLength(16)
        self.langs.currentIndexChanged.connect(lambda _i: self._filter())
        row.addWidget(self.langs)
        v.addLayout(row)

        self.status = hint_label("")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        v.addWidget(self.status)
        self.loading = LoadingBar()
        self.loading.hide()
        v.addWidget(self.loading)
        self.b_retry = QPushButton(_("Try again"))
        icons.set_icon(self.b_retry, "reload")
        self.b_retry.clicked.connect(owner.fetch_list)
        self.b_retry.hide()
        v.addWidget(self.b_retry, 0, Qt.AlignmentFlag.AlignLeft)

        self.scroller = QScrollArea()
        self.scroller.setWidgetResizable(True)
        self.scroller.setFrameShape(QFrame.Shape.NoFrame)
        self.scroller.setMinimumHeight(320)
        self.scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        self.list = QVBoxLayout(inner)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(8)
        self.list.addStretch(1)
        self.scroller.setWidget(inner)
        v.addWidget(self.scroller, 1)
        self.rows: dict[str, VoiceRow] = {}

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.count = hint_label("")
        foot.addWidget(self.count, 1)
        done = QPushButton(_("Done"))
        done.setObjectName("primary")
        done.setDefault(True)
        done.clicked.connect(self.close)
        foot.addWidget(done)
        v.addLayout(foot)
        self.resize(560, 640)
        fit.watch(self)

    # ------------------------------------------------------------ the list
    def fill(self):
        """(Re)make the rows from the owner's list, and the language filter."""
        voices = self.owner.catalog
        if [r for r in self.rows] != [x.key for x in voices]:
            for r in self.rows.values():
                self.list.removeWidget(r)
                r.hide()
                r.deleteLater()
            self.rows = {}
            regions: dict[str, set[str]] = {}
            for x in voices:
                regions.setdefault(x.language.split("-")[0], set()).add(x.language)
            for x in voices:
                lang = language_label(x.language, len(regions[x.language.split("-")[0]]) > 1)
                r = VoiceRow(x, lang)
                r.b_hear.setVisible(self.owner.engine is not None)
                r.b_hear.clicked.connect(lambda _c=False, x=x, r=r: self.owner.hear(x, r.b_hear))
                r.b_get.clicked.connect(lambda _c=False, x=x: self.owner.download(x))
                r.b_remove.clicked.connect(lambda _c=False, x=x: self.owner.remove(x.key))
                self.rows[x.key] = r
                self.list.insertWidget(self.list.count() - 1, r)
            self._fill_langs()
        self.show_states()
        self._filter()

    def _fill_langs(self):
        keep = self.langs.currentData()
        self.langs.blockSignals(True)
        self.langs.clear()
        self.langs.addItem(_("All languages"), ALL)
        self.langs.addItem(_("Downloaded"), DOWNLOADED)
        counts: dict[str, int] = {}
        for x in self.owner.catalog:
            base = x.language.split("-")[0]
            counts[base] = counts.get(base, 0) + 1
        names = {b: language_label(b) for b in counts}
        for b in sorted(counts, key=lambda b: names[b].casefold()):
            self.langs.addItem(_("{language} ({count})", language=names[b], count=counts[b]), b)
        self.langs.setCurrentIndex(max(0, self.langs.findData(keep)))
        self.langs.blockSignals(False)

    def _filter(self):
        words = self.search.text().lower().split()
        lang = self.langs.currentData() or ALL
        shown = 0
        for key, r in self.rows.items():
            ok = (all(w in r.search_text for w in words)
                  and (lang == ALL or (lang == DOWNLOADED and vc.is_downloaded(key))
                       or r.v.language.split("-")[0] == lang))
            r.setVisible(ok)
            shown += ok
        if self.rows and not shown:
            self.status.setText(_("No voices match.") if lang != DOWNLOADED or words
                                else _("No voices downloaded yet."))
            self.status.show()
        elif self.rows:
            self.status.hide()
        self.count.setText(ngettext("{n} voice", "{n} voices", shown) if self.rows else "")

    def show_states(self):
        o = self.owner
        m = o.panel.module
        ready = can_read(m)
        kokoro = can_read(m, "kokoro")
        offline = net.offline()
        why = (_("You're offline: switch Offline mode off to download voices.") if offline
               else _("Needs the AI voices add-on first: it reads these voices."))
        why_kokoro = why if offline or not ready else _(
            "Needs the newest AI voices: update them first. They read Kokoro voices.")
        for key, r in self.rows.items():
            k = r.v.engine == "kokoro"
            r.show_state(vc.is_downloaded(key), o.jobs.get(key),
                         (kokoro if k else ready) and not offline,
                         why_kokoro if k else why, o.errors.get(key, ""))
            r.b_hear.setEnabled(not offline or vc.cache_dir().joinpath(
                "samples", r.v.asset + ".mp3").is_file())
        has_kokoro = any(r.v.engine == "kokoro" for r in self.rows.values())
        self._show_needs(ready, offline, kokoro or not has_kokoro)

    def _show_needs(self, ready: bool, offline: bool, kokoro: bool = True):
        p = self.owner.panel
        m = p.module
        if ready and kokoro and not offline:
            self.needs.hide()
            return
        if offline:
            words = _("You're offline: switch Offline mode off to download voices.")
            verb, btn = "", None
        elif m is None:
            words = _("These voices are read by the AI voices add-on (about 180 MB). Get it "
                      "first, then download the voices you like.")
            verb, btn = _("Get AI voices"), p.b_get
        elif m.installed and ready:     # reads Piper's, not yet Kokoro's
            words = _("Kokoro voices need the newest AI voices: update them first.")
            verb, btn = _("Update AI voices"), p.b_update
        elif m.installed:
            words = _("These voices need the newest AI voices: update them first.")
            verb, btn = _("Update AI voices"), p.b_update
        else:
            words = _("These voices are read by the AI voices add-on: install it first.")
            verb, btn = _("Install AI voices"), p.b_install
        self.needs_words.setText(words)
        self.b_addon.setText(verb)
        self._addon_btn = btn
        self.b_addon.setVisible(btn is not None and not p.installing())
        self.needs.show()

    def _get_addon(self):
        btn = getattr(self, "_addon_btn", None)
        if btn is not None:
            usage.used("computer-voices-get-addon")
            # Update is an item of the add-on's ⋯ menu (a QAction), Get / Install are buttons
            if isinstance(btn, QAction):
                btn.trigger()
            else:
                btn.click()
            self.b_addon.hide()

    def show_loading(self, on: bool, error: str = ""):
        # On retry, showing the bar before hiding the old error controls
        # makes Qt grow the window for both states, even on a short screen.
        if on:
            self.b_retry.hide()
            self.status.setText(_("Getting the list of voices…"))
        self.loading.setVisible(on)
        (self.loading.start if on else self.loading.stop)()
        self.b_retry.setVisible(bool(error) and not on)
        if on:
            self.status.show()
        elif error:
            self.status.setText(error)
            self.status.show()
        theme.set_tone(self.status, "error" if error else "")


class ComputerVoices(QObject):
    """The downloaded voices' cards and the Download voices card (see the module). The
    cards go in the AI voices panel's server grid (`cards()`, placed by the panel)."""

    picked = Signal(str, bool)      # a downloaded voice's card: its id, on
    voices_changed = Signal()       # one was downloaded or removed: the lists reload
    _listed = Signal(object, str)   # the voices there are, an error ("": none)
    _progress = Signal(str, int)    # a download's key, its percentage
    _got = Signal(str, str)         # a download's key, its error ("": it's in)
    _heard = Signal(object, object, float, str)   # button, audio, gain, error

    def __init__(self, panel, engine=None):
        super().__init__(panel)
        self.panel = panel
        self.engine = engine
        self.catalog: list[vc.Voice] = vc.offline_catalog()
        self.jobs: dict[str, int] = {}       # downloads under way: key -> percentage
        self.errors: dict[str, str] = {}     # the last failed download's words, per key
        self.window_: CatalogWindow | None = None
        self._listing = False
        self._current = ""
        self._listed.connect(self._on_listed)
        self._progress.connect(self._on_progress)
        self._got.connect(self._on_got)
        self._heard.connect(self._on_heard)
        self.tiles: dict[str, VoiceTile] = {}
        t = self.get_tile = VoiceTile(_("Download voices"))
        t.setParent(panel)
        t.setCheckable(False)
        t.star.hide()
        t.set_detailed(True)
        icons.set_icon(t, "download", "muted", size=TILE_ART, gap=False)
        t.set_detail(_("Free, many languages"))
        t.setIconSize(QSize(TILE_ART, TILE_ART))
        t.setCursor(Qt.CursorShape.PointingHandCursor)
        t.clicked.connect(self.open_list)
        self.refresh(place=False)

    def window(self):
        return self.panel.window()

    def cards(self) -> list[VoiceTile]:
        """The cards, in order, for the panel's grid."""
        return [*self.tiles.values(), self.get_tile]

    # ------------------------------------------------------------ the cards
    def refresh(self, place: bool = True):
        """The downloaded voices' cards again (one was downloaded or removed)."""
        have = vc.installed()
        if list(have) != list(self.tiles):
            for b in self.tiles.values():
                b.hide()
                b.deleteLater()
            self.tiles = {}
            for vid, (_f, lang, name) in have.items():
                b = ServerTile(name.rsplit(" (", 1)[0])
                b.setParent(self.panel)
                b.set_detailed(True)
                # Kokoro and Piper both have a "Siwis": the card says which it is
                b.set_detail(_("{language} · Kokoro", language=language_label(lang))
                             if engine_of(vid[len(vc.PREFIX):]) == "kokoro"
                             else language_label(lang))
                icons.set_icon(b, "speech", "muted", size=TILE_ART, gap=False)
                b.setIconSize(QSize(TILE_ART, TILE_ART))
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.clicked.connect(lambda on, i=vid: self._card_clicked(i, on))
                b.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                b.customContextMenuRequested.connect(
                    lambda pos, i=vid, b=b: self._menu(i, b.mapToGlobal(pos)))
                self.tiles[vid] = b
        self.set_current(self._current)
        if place:
            self.panel._place_servers()

    def _card_clicked(self, vid: str, on: bool):
        """It reads typed lines; without the add-on that reads it, the list opens
        instead, which says so and has its Get button (a card that did nothing looked
        broken)."""
        if not can_read(self.panel.module, engine_of(vid[len(vc.PREFIX):])):
            self.tiles[vid].setChecked(vid == self._current)
            self.open_list()
            return
        usage.used("computer-voice-card")
        self.picked.emit(vid, on)

    def set_current(self, voice: str):
        """The computer voice reading typed lines now: its card lit."""
        self._current = voice
        for vid, b in self.tiles.items():
            b.setChecked(vid == voice)

    def _menu(self, vid: str, pos):
        key = vid[len(vc.PREFIX):]
        m = QMenu(self.panel)
        v = next((x for x in self.catalog if x.key == key), None)
        if v is not None and self.engine is not None:
            m.addAction(icons.icon("headphones"), _("Hear it"),
                        lambda: self.hear(v, self.tiles.get(vid)))
            m.addSeparator()
        m.addAction(icons.icon("trash", "danger_text"), _("Remove"), lambda: self.remove(key))
        m.exec(pos)

    # ------------------------------------------------------------ the list
    def open_list(self):
        usage.used("computer-voices-list")
        if self.window_ is None:
            self.window_ = CatalogWindow(self)
        w = self.window_
        w.fill()
        w.show()
        w.raise_()
        w.activateWindow()
        if not self.catalog or not self._listing:
            self.fetch_list()

    def fetch_list(self):
        """Ask GitHub for the list (it may have new voices); the one from last time
        shows meanwhile."""
        if self._listing:
            return
        if net.offline():
            self._on_listed(None, "" if self.catalog else
                            _("You're offline: the list of voices needs the internet."))
            return
        self._listing = True
        if self.window_ is not None and not self.catalog:
            self.window_.show_loading(True)

        def work():
            try:
                busy.emit(self._listed, vc.fetch_catalog(), "")
            except Exception as e:  # noqa: BLE001 - the window must come back
                if not isinstance(e, (OSError, ValueError, updates.UpdateError)):
                    log.exception("couldn't read the list of computer voices")
                busy.emit(self._listed, None, _("Couldn't get the list of voices: {error}",
                                                error=errors.plain(e)))
        threading.Thread(target=work, name="computer-voices-list", daemon=True).start()

    def _on_listed(self, voices, error: str):
        self._listing = False
        if voices is not None:
            self.catalog = voices
        w = self.window_
        if w is None:
            return
        w.show_loading(False, error if not self.catalog else "")
        if error and self.catalog:
            busy.toast(w, html.escape(error), "warn")
        w.fill()

    # ------------------------------------------------------------ download / remove
    def download(self, v: vc.Voice):
        if v.key in self.jobs:
            return
        usage.used("computer-voice-download")
        self.jobs[v.key] = 0
        self.errors.pop(v.key, None)
        self._states()

        def progress(done: int, total: int):
            if total:
                busy.emit(self._progress, v.key, done * 100 // total)

        def work():
            try:
                vc.download(v, progress)
                busy.emit(self._got, v.key, "")
            except Exception as e:  # noqa: BLE001 - its button must come back
                if not isinstance(e, (OSError, updates.UpdateError)):
                    log.exception("computer voice download")
                busy.emit(self._got, v.key, errors.plain(e))
        threading.Thread(target=work, name="computer-voice-get", daemon=True).start()

    def _on_progress(self, key: str, percent: int):
        if key in self.jobs and percent != self.jobs[key]:
            self.jobs[key] = percent
            r = self.window_.rows.get(key) if self.window_ is not None else None
            if r is not None:
                r.b_get.setText(_("Downloading… {percent}%", percent=percent))

    def _on_got(self, key: str, error: str):
        self.jobs.pop(key, None)
        v = next((x for x in self.catalog if x.key == key), None)
        if error:
            self.errors[key] = _("Couldn't download it: {error}", error=error)
        else:
            achievements.add("cv_downloaded", key)
            busy.toast(self.window_ if self.window_ is not None and self.window_.isVisible()
                       else self.window(), _("✓ {voice} is downloaded. Its card is under Computer "
                                    "voices.", voice=v.name if v else key), "ok")
            self.refresh()
            self.voices_changed.emit()
        self._states()

    def remove(self, key: str):
        usage.used("computer-voice-remove")
        vid = vc.PREFIX + key
        if vid == self._current:
            self.picked.emit(vid, False)   # Windows' voice reads typed lines again
        try:
            vc.remove(key)
        except OSError as e:
            busy.toast(self.window(), html.escape(_("Couldn't remove it: {error}",
                                                    error=errors.plain(e))), "error")
            return
        self.refresh()
        self.voices_changed.emit()
        self._states()

    def _states(self):
        if self.window_ is not None:
            self.window_.show_states()
            self.window_._filter()

    def addon_changed(self):
        """The AI voices add-on came, went or was updated."""
        self.refresh()
        self._states()

    # ------------------------------------------------------------ Hear it
    def hear(self, v: vc.Voice, button):
        if self.engine is None or button is None:
            return
        usage.used("computer-voice-hear")
        busy.set_busy(button, True)

        def work():
            try:
                from soundboard.sounds import library
                data = library.decode(str(vc.sample(v)))
                busy.emit(self._heard, button, data, library.level_gain(data), "")
            except Exception as e:  # noqa: BLE001 - the button must come back
                if not isinstance(e, (OSError, ValueError, updates.UpdateError)):
                    log.exception("computer voice sample")
                busy.emit(self._heard, button, None, 1.0, errors.plain(e))
        threading.Thread(target=work, name="computer-voice-hear", daemon=True).start()

    def _on_heard(self, button, data, gain: float, error: str):
        try:
            busy.set_busy(button, False)
        except RuntimeError:   # its row or card is gone
            pass
        if error:
            busy.toast(self.window_ if self.window_ is not None and self.window_.isVisible()
                       else self.window(), html.escape(_("Couldn't play the sample: {error}",
                                                         error=error)), "error")
            return
        if self.engine is not None and data is not None:
            self.engine.play(SAMPLE_ID, data, gain, preview=True)
