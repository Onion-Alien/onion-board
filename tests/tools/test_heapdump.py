"""CI keeps a crash dump of a test worker Windows ended for a damaged heap
(tests/native/heapdump.cpp): Windows' own dumps leave that kind of crash out."""
import os
import subprocess
import sys

import heaprecord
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


OVERRUN = """
import ctypes, faulthandler, os, threading
faulthandler.enable()
ctypes.WinDLL(os.environ["OB_HEAPDUMP_DLL"])
SIZE = %d
class WritesTooFar(ctypes.c_char * SIZE): pass
class ItsNeighbour(ctypes.c_char * SIZE): pass
made = [(WritesTooFar if k %% 2 else ItsNeighbour)() for k in range(400)]
at = {ctypes.addressof(x): x for x in made}
step = (SIZE + 8 + 15) // 16 * 16
one, two = next((x, at[a + step]) for a, x in at.items()
                if type(x) is WritesTooFar and type(at.get(a + step)) is ItsNeighbour)
del at, made[:]
crt = ctypes.CDLL("ucrtbase")
crt._aligned_malloc.restype = ctypes.c_void_p
crt._aligned_free.argtypes = [ctypes.c_void_p]
def busy():     # other threads in the heap, as in a real worker
    while True:
        crt._aligned_free(crt._aligned_malloc(300000, 16))
for _ in range(3):
    threading.Thread(target=busy, daemon=True).start()
ctypes.memset(ctypes.addressof(one), 0x42, step)
del two
"""


@pytest.mark.windows
@pytest.mark.skipif("OB_HEAPDUMP_DLL" not in os.environ, reason="only CI's test jobs build it")
@pytest.mark.parametrize("size", [5000, 40000])
def test_the_record_names_what_wrote_past_its_end(tmp_path, monkeypatch, size):
    """Read from the full dump: the damaged block, and whose memory is just before it."""
    monkeypatch.setattr(heaprecord, "CDB", tmp_path / "none.exe")   # (its symbols take a while)
    full, out = tmp_path / "full", tmp_path / "out"
    full.mkdir()
    out.mkdir()
    done = subprocess.run([sys.executable, "-c", OVERRUN % size],
                          env={**os.environ, "OB_CRASH_DUMPS": str(out),
                               "OB_FULL_DUMPS": str(full)},
                          capture_output=True, timeout=90)
    assert done.returncode & 0xFFFFFFFF == 0xC0000374, done.stderr
    heaprecord.main(full, out)
    (kept,) = out.glob("heap-*.txt")
    text = kept.read_text("utf-8")
    before = text.split("WHAT IS BEFORE IT")[1].split("The bytes before it")[0]
    assert "type WritesTooFar" in before, text
    assert "BBBBBBBBBBBBBBBB" in text and "ucrtbase.dll+" in text, text


def test_what_looks_like_a_token_is_kept_out():
    for secret in (b"ghs_16C7e42F", b"AUTHORIZATION: basic eA==", b"eyJhbGciOiJIUzI1"):
        assert heaprecord.secret(b"\0\1" + secret)
        assert heaprecord.secret(secret.decode().encode("utf-16-le"))
    assert not heaprecord.secret(b"QWidget\0eyJ")


@pytest.mark.windows
@pytest.mark.skipif("OB_HEAPDUMP_DLL" not in os.environ, reason="only CI's test jobs build it")
def test_a_damaged_heap_leaves_a_dump(tmp_path):
    done = subprocess.run([sys.executable, "-c", BREAK_THE_HEAP],
                          env={**os.environ, "OB_CRASH_DUMPS": str(tmp_path),
                               "OB_FULL_DUMPS": ""},
                          capture_output=True, timeout=60)
    assert done.returncode & 0xFFFFFFFF == 0xC0000374, done.stderr
    (dump,) = tmp_path.glob("heap-*.dmp")
    assert dump.read_bytes()[:4] == b"MDMP"
