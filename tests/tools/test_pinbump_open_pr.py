"""The weekly pin bumps' PR step (scripts/pinbump/open_pr.py)."""
from __future__ import annotations

import importlib
import json
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent.parent / "scripts" / "pinbump"


def test_a_pin_edited_on_windows_is_committed_with_lf(tmp_path, monkeypatch):
    """The checkers run on Windows, where the checkout is CRLF: copied back as it was,
    the PR changed every line of the file instead of the pin's two."""
    monkeypatch.syspath_prepend(str(SCRIPTS))
    open_pr = importlib.import_module("open_pr")
    common = open_pr.common
    rel = "soundboard/online/tools/torget.py"
    root, bundle = tmp_path / "repo", tmp_path / "out" / "tor"
    for folder in (root, bundle / "files"):
        (folder / rel).parent.mkdir(parents=True)
    (root / rel).write_bytes(b'VERSION = "1"\nSHA256 = "a"\n')
    (bundle / "files" / rel).write_bytes(b'VERSION = "2"\r\nSHA256 = "b"\r\n')
    (bundle / "pr.json").write_text(json.dumps(
        {"name": "tor", "version": "2", "files": [rel], "title": "t", "body": "b"}),
        encoding="utf-8")
    opened = []
    monkeypatch.setattr(common, "ROOT", root)
    monkeypatch.setattr(common, "git", lambda *a, **k: "")
    monkeypatch.setattr(common, "open_pr", lambda *a: opened.append(a[0]))

    assert open_pr.main(str(tmp_path / "out")) == 0
    assert opened == ["tor"]
    assert (root / rel).read_bytes() == b'VERSION = "2"\nSHA256 = "b"\n'
