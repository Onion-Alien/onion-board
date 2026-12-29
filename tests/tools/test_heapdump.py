"""CI keeps a crash dump of a test worker Windows ended for a damaged heap
(tests/native/heapdump.cpp): Windows' own dumps leave that kind of crash out."""
import os
import subprocess
import sys

import pytest

BREAK_THE_HEAP = """
import ctypes, faulthandler, gc, os
faulthandler.enable()
ctypes.WinDLL(os.environ["OB_HEAPDUMP_DLL"])
gc.disable()
blocks = [bytearray(5000) for _ in range(40)]
starts = [ctypes.addressof((ctypes.c_char * 5000).from_buffer(b)) for b in blocks]
gc.collect()
for start in starts:
    ctypes.memset(start - 16, 0x41, 16)   # Windows' own note in front of each block
del blocks
gc.collect()
"""


@pytest.mark.windows
@pytest.mark.skipif("OB_HEAPDUMP_DLL" not in os.environ, reason="only CI's test jobs build it")
def test_a_damaged_heap_leaves_a_dump(tmp_path):
    done = subprocess.run([sys.executable, "-c", BREAK_THE_HEAP],
                          env={**os.environ, "OB_CRASH_DUMPS": str(tmp_path)},
                          capture_output=True, timeout=60)
    assert done.returncode & 0xFFFFFFFF == 0xC0000374, done.stderr
    (dump,) = tmp_path.glob("heap-*.dmp")
    assert dump.read_bytes()[:4] == b"MDMP"
