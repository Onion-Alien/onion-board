"""Location of bundled media and translation catalogs."""
import sys
from pathlib import Path


def asset_root() -> Path:
    """PyInstaller puts the contents of assets directly into its bundle."""
    bundle = getattr(sys, "_MEIPASS", None)
    return Path(bundle) if bundle else Path(__file__).resolve().parents[2] / "assets"
