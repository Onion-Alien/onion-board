"""The manifest the built app ships (tools/packaging/installer/onionboard.manifest): the
segment heap, which gives freed memory back to Windows, beside what PyInstaller's own
one asks for."""
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
MANIFEST = ROOT / "tools" / "packaging" / "installer" / "onionboard.manifest"
V3 = "{urn:schemas-microsoft-com:asm.v3}"


def test_the_app_asks_for_the_segment_heap_and_no_admin_rights():
    root = ET.fromstring(MANIFEST.read_bytes())
    settings = root.find(f"{V3}application/{V3}windowsSettings")
    assert settings is not None
    said = {child.tag.split("}")[1]: (child.text, child.tag) for child in settings}
    # (Windows ignores it, silently, under any other namespace)
    assert said["heapType"] == ("SegmentHeap", "{http://schemas.microsoft.com/SMI/2020/"
                                               "WindowsSettings}heapType")
    assert said["longPathAware"][0] == "true"
    level = root.find(f"{V3}trustInfo/{V3}security/{V3}requestedPrivileges/"
                      f"{V3}requestedExecutionLevel")
    assert level is not None and level.get("level") == "asInvoker"


def test_the_build_uses_it():
    build = (ROOT / "tools" / "build.ps1").read_text(encoding="utf-8")
    assert r"--manifest tools\packaging\installer\onionboard.manifest" in build
