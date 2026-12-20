"""Moving a consumer must not change which assets it reads."""
import sys
from pathlib import Path

from soundboard.core.assets import asset_root


def test_assets_in_source_and_bundle(tmp_path, monkeypatch):
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert asset_root() == Path(__file__).resolve().parents[2] / "assets"
    for folder in ("radio", "lang", "art", "backgrounds"):
        assert (asset_root() / folder).is_dir()
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert asset_root() == tmp_path
