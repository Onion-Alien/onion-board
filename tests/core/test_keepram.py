"""The part of the app in use stays in RAM on a PC short of memory
(soundboard.core.runtime.keepram)."""
import subprocess
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest

from soundboard.core.runtime import keepram

MB = 1 << 20


class FakeWindows:
    """`pages`: numbers of the 4 kB pages in RAM."""

    def __init__(self, pages):
        self.pages, self.locked, self.allowed = pages, set(), 0
        self.gives_way, self.reads = False, []

    def allow(self, mb):
        self.allowed = mb
        return True

    def in_ram(self):
        return np.array(sorted(self.pages), np.uint64) * keepram.PAGE

    def lock(self, pages, on=True):
        n = {int(p) // keepram.PAGE for p in pages}
        self.locked = self.locked | n if on else self.locked - n
        return pages

    def give_way(self, on):
        self.gives_way = on

    def bring_back(self, pages):
        assert self.gives_way   # (or the window's own reads wait behind these)
        self.reads.append({int(p) // keepram.PAGE for p in pages})
        self.pages |= self.reads[-1]


def keeper(pages, keep_mb=1, most_mb=2):
    k = keepram.Keeper.__new__(keepram.Keeper)
    k.keep, k.most, k._win, k._held, k._told = keep_mb, most_mb, FakeWindows(pages), None, False
    k._usual, k._back, k._noted = None, None, 0.0
    return k


def test_what_windows_left_of_the_app_is_kept_when_the_pc_runs_short():
    k = keeper(set(range(100)))
    k.check(60, MB // 2)
    assert not k._win.locked            # memory to spare: nothing is locked
    k.check(80, 5 * MB)
    assert not k._win.locked            # not cut down yet: can't tell what's in use
    assert k.check(80, MB // 2) == keepram.HELD_S   # (its next looks cost more: fewer)
    assert k._win.locked == set(range(100))
    k._win.pages |= {500, 501}          # read back from the disk since
    k.check(90, MB // 2)
    assert {500, 501} <= k._win.locked
    k.check(70, MB // 2)
    assert len(k._win.locked) == 102    # in between: as it was
    assert k._win.allowed
    k.check(60, MB // 2)
    assert not k._win.locked and k.held_mb == 0 and k._win.allowed == 0


def test_it_never_locks_more_than_its_share():
    k = keeper(set(range(400)))
    k.check(80, MB // 2)
    k._win.pages |= set(range(400, 2000))
    for _i in range(3):
        k.check(80, 8 * MB)             # (over KEEP_MB now: it goes on with what it has)
    assert len(k._win.locked) == 2 * MB // keepram.PAGE == round(k.held_mb * 256)


def test_memory_the_app_freed_makes_room_for_more():
    k = keeper(set(range(512)))         # all of its share
    k.check(80, MB // 2)
    k._win.pages = set(range(100, 512)) | {900}
    k.check(80, MB // 2)
    assert 900 in k._win.locked and k.held_mb < 2


def test_an_app_moved_out_is_read_back_once_there_is_memory_again():
    """A game filled the memory and closed: Windows leaves the app on the disk, and the
    window then stood still for 11 s with 3 GB free, reading itself back bit by bit."""
    k = keeper(set(range(1000)))
    k.check(40, 1000 * keepram.PAGE)         # memory to spare: what it has is noted
    k._win.pages = set(range(100)) | {5000}  # the game came and went between two looks
    k.check(40, 101 * keepram.PAGE)
    assert set().union(*k._win.reads) == set(range(100, 1000))
    assert max(map(len, k._win.reads)) * 4 <= keepram.PIECE_KB   # never a big gulp
    assert not k._win.gives_way and not k._win.locked
    k._win.reads.clear()
    k.check(40, 1001 * keepram.PAGE)
    assert not k._win.reads                  # and once is enough


def test_reading_back_stops_when_the_pc_fills_up_again(monkeypatch):
    monkeypatch.setattr(keepram, "BACK_S", 0.0)
    k = keeper(set(range(1000)))
    k.check(40, 1000 * keepram.PAGE)
    k._win.pages = set(range(100))
    assert k.check(40, 100 * keepram.PAGE) == 0   # more to read: looks again at once
    k.check(70, 100 * keepram.PAGE)
    assert k._back is None and len(k._win.pages) == 100


def test_a_little_less_in_ram_is_left_alone():
    k = keeper(set(range(1000)))
    k.check(40, 1000 * keepram.PAGE)
    k._win.pages = set(range(800))
    k.check(40, 800 * keepram.PAGE)
    assert len(k._win.pages) == 800


def test_unknown_numbers_change_nothing():
    k = keeper(set(range(10)))
    k.check(None, MB)
    k.check(90, None)
    assert not k._win.locked


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' memory calls")
def test_windows_really_locks_it_and_lets_go():
    """The real calls, in a process of its own."""
    code = textwrap.dedent("""
        import ctypes, sys
        import numpy as np
        from soundboard.core.runtime import keepram
        k = keepram.Keeper(keep_mb=4096, most_mb=64)
        query = ctypes.WinDLL("psapi").QueryWorkingSetEx
        query.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong)
        def locked(pages):   # how many Windows calls locked (bit 22)
            info = np.zeros(2 * len(pages), np.uint64)
            info[0::2] = pages
            assert query(ctypes.c_void_p(-1), info.ctypes.data, info.nbytes)
            return int(np.count_nonzero(info[1::2] & np.uint64(1 << 22)))
        k.check(80, 1)
        held = k._held
        print(round(k.held_mb), locked(held) == len(held))
        k.check(50, 1)
        low, high, flags = ctypes.c_size_t(), ctypes.c_size_t(), ctypes.c_ulong()
        assert ctypes.WinDLL("kernel32").GetProcessWorkingSetSizeEx(
            ctypes.c_void_p(-1), ctypes.byref(low), ctypes.byref(high), ctypes.byref(flags))
        assert low.value < 1 << 20 and not flags.value & 1, (low, flags)
        print(locked(held), k.held_mb)
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60, cwd=Path(__file__).resolve().parents[2])
    mb, all_locked, left, held = out.stdout.split()
    assert 20 <= int(mb) <= 64 and all_locked == "True", out.stderr
    assert left == "0" and float(held) == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' memory calls")
def test_a_freed_page_does_not_keep_its_neighbours_locked():
    """Windows refuses a whole stretch when one page of it is gone."""
    code = textwrap.dedent("""
        import ctypes
        import numpy as np
        from soundboard.core.runtime import keepram
        k32 = ctypes.WinDLL("kernel32")
        k32.VirtualAlloc.restype = ctypes.c_void_p
        k32.VirtualAlloc.argtypes = (ctypes.c_void_p, ctypes.c_size_t,
                                     ctypes.c_ulong, ctypes.c_ulong)
        k32.VirtualFree.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong)
        query = ctypes.WinDLL("psapi").QueryWorkingSetEx
        query.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong)
        at = k32.VirtualAlloc(None, 8 * 4096, 0x3000, 4)
        pages = np.arange(at, at + 8 * 4096, 4096, dtype=np.uint64)
        w = keepram._Windows()
        assert w.allow(8)
        assert len(w.lock(pages)) == 8
        assert k32.VirtualFree(at + 3 * 4096, 4096, 0x4000)   # give one page back
        w.lock(pages, on=False)
        info = np.zeros(16, np.uint64)
        info[0::2] = pages
        assert query(ctypes.c_void_p(-1), info.ctypes.data, info.nbytes)
        print(int(np.count_nonzero(info[1::2] & np.uint64(1 << 22))))
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60, cwd=Path(__file__).resolve().parents[2])
    assert out.stdout.strip() == "0", out.stdout + out.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' memory calls")
def test_windows_really_brings_it_back():
    """The real calls, in a process of its own: emptied out of RAM, with a piece freed
    since, then read back."""
    code = textwrap.dedent("""
        import ctypes
        import numpy as np
        from soundboard.core.runtime import keepram
        from soundboard.core.diagnostics.hangwatch import working_set
        k32 = ctypes.WinDLL("kernel32")
        k32.VirtualAlloc.restype = ctypes.c_void_p
        k32.VirtualAlloc.argtypes = (ctypes.c_void_p, ctypes.c_size_t,
                                     ctypes.c_ulong, ctypes.c_ulong)
        k32.VirtualFree.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong)
        mine = np.random.bytes(40 << 20)
        at = k32.VirtualAlloc(None, 8 << 20, 0x3000, 4)
        ctypes.memset(at, 7, 8 << 20)
        k = keepram.Keeper()
        k.check(40, working_set())
        before = working_set()
        k32.VirtualFree(at, 0, 0x8000)
        empty = ctypes.WinDLL("psapi").EmptyWorkingSet
        empty.argtypes = (ctypes.c_void_p,)
        assert empty(ctypes.c_void_p(-1))
        out = working_set()
        while not k.check(40, out):
            pass
        print(before >> 20, out >> 20, working_set() >> 20)
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60, cwd=Path(__file__).resolve().parents[2])
    assert out.returncode == 0, out.stderr
    before, emptied, after = map(int, out.stdout.split())
    assert emptied < before / 2 and after >= before - 12, out.stdout
