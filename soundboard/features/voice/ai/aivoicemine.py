"""The AI voices card's own voices and voice settings: making, editing and deleting your
voices (with Undo), pitch, the backup voice. Mixed into AiVoicePanel (aivoicepanel.py)."""
from __future__ import annotations

import logging
import html
from typing import TYPE_CHECKING, Any

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QDialog, QWidget

from soundboard.core.community import achievements
from soundboard.core.reports import usage
from soundboard.i18n import _, ngettext
from soundboard.speech.ai import aivoicelist as avl
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import art
from soundboard.features.voice.presets import voicepics
from soundboard.features.voice.ai.aivoicebrowser import AiVoiceEditor

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    class _Panel(QWidget):
        # what AiVoicePanel itself provides, for the type checker only
        def __getattr__(self, name: str) -> Any: ...
else:
    _Panel = object


class AiVoiceMine(_Panel):
    """AiVoicePanel's own voices, pitch and backup voice."""

    # ------------------------------------------------------------ your own voices
    def can_make(self) -> bool:
        """Any copy of the add-on: the one you downloaded gets your voices written into
        its voices.json, one shipped with the app reads them from your file."""
        return self.module is not None

    def _play_sample(self, data):
        assert self.engine is not None   # only offered with one
        self.engine.play("__ai_voice_sample", data, 1.0, preview=True)

    def edit(self, vid: str | None):
        """Make one of your own voices (None) or change one."""
        if not self.can_make():
            return
        if vid is None and self.store.full():
            busy.toast(self, html.escape(ngettext(
                "⚠ You have {n} voice of your own already: delete it to make another.",
                "⚠ You have {n} voices of your own already: delete one to make another.",
                avl.MAX_VOICES).removeprefix("⚠ ")), "warn")
            return
        built = [vo for vo in self.voices if not avl.is_mine(vo)]
        # on the window, not this card: the card's styles would reach into the dialog
        d = AiVoiceEditor(built, self.store.get(vid) if vid else None, self.previewer,
                          self.window())
        if d.exec() == QDialog.DialogCode.Accepted and self.store.put(d.result_voice()) is not None:
            self._resync()
            if vid is None:
                usage.used("ai-voice-made")
                self.pick(d.result_voice()["id"])

    def change_picture(self, vid: str):
        """Pick a picture for one of your voices (one of the app's, a file or a pasted
        one)."""
        vo = self.store.get(vid)
        if vo is None:
            return
        ok, img = voicepics.ask(self.window(), str(vo.get("name", "") or ""))
        if not ok:
            return
        if not art.write_square(img, avl.picture_path(vid)):
            busy.toast(self, html.escape(_("Couldn't save that picture.")), "warn")
            return
        self._resync()
        self.voice_pictured.emit(vid)

    def _share_payload(self, vid: str) -> tuple[dict, dict] | None:
        """(voice, payload) for one of your own AI voices if it can be shared as a code."""
        from soundboard.online.services import storevoices
        vo = self.store.get(vid) or next((v for v in self.voices if v.get("id") == vid), None)
        if vo is None:
            return None
        payload = storevoices.pack_ai(vo)
        return (vo, payload) if storevoices.can_share(payload) else None

    def can_copy_code(self, vid: str) -> bool:
        """True if this AI voice has a blend that can be copied as a share code."""
        return self._share_payload(vid) is not None

    def copy_code(self, vid: str) -> str:
        """One of your own AI voices as a share code, onto the clipboard. Returns the code."""
        from PySide6.QtGui import QGuiApplication

        from soundboard.online.services import storevoices
        found = self._share_payload(vid)
        if found is None:
            return ""
        vo, payload = found
        code = storevoices.share_code(payload)
        QGuiApplication.clipboard().setText(code)
        usage.used("voice-code-shared")
        achievements.bump("ai_code")
        busy.toast(self, html.escape(_("Copied “{name}” as a share code",
                                       name=vo["name"])), "ok")
        return code

    def save_copy(self, vo: dict, name: str) -> dict | None:
        """One of your own voices made from `vo` as it is (its speakers, depth, height
        and picture), called `name`; None if it can't be (full, or not a blend)."""
        if self.store.full() or not vo.get("mix"):
            return None
        vid = str(vo.get("id", ""))
        recipe = vo.get("recipe") if avl.is_mine(vo) else None
        new = {**vo, "id": avl.new_id(), "name": avl.clean_name(name) or _("My voice"),
               "recipe": recipe or {"base": vid, "other": "", "amount": 0.0}}
        kept = self.store.put(new)
        if kept is None:
            return None
        src = (avl.picture_path(vid) if avl.is_mine(vo)
               else art.ART_DIR / f"ai-voice-{art.slug(vid)}.png")
        img = QImage(str(src)) if src.is_file() else QImage()
        if not img.isNull():
            art.write_square(img, avl.picture_path(kept["id"]))
        self._resync()
        return kept

    def delete(self, vid: str):
        item = self.store.remove(vid)
        if item is None:
            return
        log.info("my AI voices: deleted %s", vid)
        self._resync()
        self.undo_bar.show_for(_("Deleted “{name}”", name=item.name),
                               lambda: self._undo(item.id))

    def _undo(self, item_id: str):
        log.info("my AI voices: delete of %s undone", item_id)
        it = self.store.take(item_id)
        if it is not None and self.store.restore(it) is not None:
            self._resync()

    def show_deleted(self):
        from soundboard.ui.kit.deleted import DeletedDialog
        self.undo_bar.finish()

        def back(item) -> bool:
            return self.store.restore(item) is not None
        DeletedDialog(avl.KIND, "voices", back, self, source=self.store).exec()
        self._resync()

    def _auto_toggled(self, on: bool):
        self.s["auto_pitch"] = on
        self.ctl.set_auto_pitch(on)
        self._emit()

    def _show_pitch(self):
        st = self.sl_pitch.value() / 2
        self.lbl_pitch.setText("0" if st == 0 else f"{st:+g}")

    def _pitch_moved(self, _v):
        self._show_pitch()
        if not self.sl_pitch.isSliderDown():
            self._pitch_released()

    def _pitch_released(self):
        st = self.sl_pitch.value() / 2
        if st != self.s["pitch"]:
            self.s["pitch"] = st
            if self.ctl.running:
                self.ctl.set_voice(self.s["voice"], st)
            self._emit()

    def _backup_picked(self, *_):
        self.s["backup"] = self.cb_backup.currentData() or "voice"
        self.ctl.set_backup(self.s["backup"])
        if self.status() == "failed":
            self._state(self.failure_text(getattr(self, "_failure_error", "")))
        elif self.status() == "starting":
            self._state(self._starting_text())
        self._emit()
