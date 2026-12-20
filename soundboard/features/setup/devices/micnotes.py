"""Microphone advice shared by setup prompts, alerts and status messages."""
from soundboard.i18n import _


def clean_mic_note(rich: bool = True) -> str:
    """The sentence after "turn its noise suppression off": Onion Board's Clean mic
    does it instead. "" when Clean mic isn't in this copy (no RNNoise)."""
    from soundboard.voicefx import cleanmic
    if not cleanmic.available():
        return ""
    if rich:
        return _("Onion Board's <b>Clean mic</b> (Settings → Audio) takes out the noise "
                 "instead.")
    return _("Onion Board's Clean mic (Settings → Audio) takes out the noise instead.")
