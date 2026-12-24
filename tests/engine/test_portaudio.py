"""engine.playback.portaudio: the WDM-KS part of PortAudio, which the app never uses, no
longer lists devices. It wrote past the end of its list when a device came back while it
was listing them, and the app closed without a word.

The real PortAudio, each in its own process: nothing is opened, only listed."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows' PortAudio")
ROOT = Path(__file__).resolve().parents[2]


def _run(code: str) -> str:
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                       timeout=60, creationflags=0x08000000)   # no console window
    assert r.returncode == 0, r.stderr
    return r.stdout.split()[-1]


# Stands in for Windows' answer, before the app's own code gets to it, and counts how often
# PortAudio asks for a WDM-KS device: at the start and at a re-scan.
COUNT = """
import ctypes, sounddevice
from ctypes import c_int, c_uint32, c_void_p
import engine.playback.portaudio as pa
asked = []
base = ctypes.WinDLL("libportaudio64bit.dll")._handle
slot = pa._import_slot(base, pa._LIB, pa._ASK)
fake = ctypes.WINFUNCTYPE(c_int, c_void_p, c_void_p, c_void_p, c_uint32, c_void_p)(
    lambda *a: asked.append(1) or 0)
k = ctypes.WinDLL("kernel32")
k.VirtualProtect.argtypes = [c_void_p, ctypes.c_size_t, c_uint32, c_void_p]
k.VirtualProtect(slot, 8, 4, ctypes.byref(c_uint32()))
ctypes.c_void_p.from_address(slot).value = ctypes.cast(fake, c_void_p).value
{then}
sounddevice._terminate(); sounddevice._initialize()
print(len(asked))
"""


def test_the_stand_in_sees_portaudio_ask_for_wdmks_devices():
    """The check below can fail: PortAudio as it comes asks at every re-scan."""
    assert int(_run(COUNT.format(then=""))) > 0


def test_a_rescan_never_asks_for_wdmks_devices():
    assert _run(COUNT.format(then="assert pa.skip_wdmks(base)")) == "0"


@pytest.mark.parametrize("module", ["devicelist", "enginedevices", "engine"])
def test_no_wdmks_device_is_listed_from_the_start(module):
    """...whichever part of the engine is imported first, and after a re-scan too."""
    assert _run(f"""
import engine.playback.{module}, sounddevice as sd
def left():
    names = [a["name"] for a in sd.query_hostapis()]
    assert any("WASAPI" in n for n in names), names
    return sum("WDM-KS" in names[d["hostapi"]] for d in sd.query_devices())
n = left(); sd._terminate(); sd._initialize()
print(n + left())
""") == "0"


def test_a_library_without_the_call_is_left_alone():
    """Another build of PortAudio: False, and nothing is changed."""
    assert _run("""
import ctypes
from engine.playback.portaudio import skip_wdmks
print(skip_wdmks(ctypes.WinDLL("winmm")._handle))
""") == "False"
