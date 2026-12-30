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

    def allow(self, mb):
        self.allowed = mb
        return True

    def in_ram(self):
        return np.array(sorted(self.pages), np.uint64) * keepram.PAGE

    def lock(self, pages, on=True):
        n = {int(p) // keepram.PAGE for p in pages}
        self.locked = self.locked | n if on else self.locked - n
        return pages


def keeper(pages, keep_mb=1, most_mb=2):
    k = keepram.Keeper.__new__(keepram.Keeper)
    k.keep, k.most, k._win, k._held, k._told = keep_mb, most_mb, FakeWindows(pages), None, False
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


def test_a_pc_with_memory_to_spare_never_locks_anything():
    """However much of the app is in RAM, and however long it runs."""
    k = keeper(set(range(300)))
    for load in (5, 40, 64, 40):
        for in_ram in (MB // 2, 5 * MB):
            assert k.check(load, in_ram) == keepram.CALM_S
    k.check(70, MB // 2)                # filling up, not short yet
    assert not k._win.locked and k.held_mb == 0
    assert k._win.allowed == 0          # nor asked Windows for the right to


def test_it_locks_again_the_next_time_the_pc_runs_short():
    k = keeper(set(range(100)))
    for _game in range(2):
        k.check(80, MB // 2)
        assert k._win.locked == set(range(100)) and k._win.allowed
        k.check(50, MB // 2)
        assert not k._win.locked and k._win.allowed == 0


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
        left = int(np.count_nonzero(info[1::2] & np.uint64(1 << 22)))
        print(left, len(w.lock(pages)))   # (and locking them again gets the other 7)
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60, cwd=Path(__file__).resolve().parents[2])
    assert out.stdout.split() == ["0", "7"], out.stdout + out.stderr
