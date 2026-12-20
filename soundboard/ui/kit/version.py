"""Version label shared by the window header and About page."""
import sys

from soundboard import __version__
from soundboard.i18n import _


def version_text() -> str:
    """Show the source marker only when running from Python."""
    if getattr(sys, "frozen", False):
        return __version__
    return _("{version} from source", version=__version__)
