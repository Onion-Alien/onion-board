"""The app stays in RAM, so its window never waits for a slow disk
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

    def lock(self, pages):
        self.locked |= {int(p) // keepram.PAGE for p in pages}
        return pages


def keeper(pages, keep_mb=1, most_mb=2):
    k = keepram.Keeper.__new__(keepram.Keeper)
    k.keep, k.most, k._win, k._held, k._told = keep_mb, most_mb, FakeWindows(pages), None, False
    return k


def test_the_app_is_kept_in_ram_before_the_pc_runs_short():
    """Pushed out by a game, it stayed on the disk after the game had closed: with half the
    PC's memory free the window still stood still for half a minute."""
    k = keeper(set(range(300)))
    assert k.check(40, 5 * MB) == keepram.CALM_S
    assert k._win.locked == set(range(300))
    k._win.pages |= {500, 501}          # used since
    k.check(60, 5 * MB)
    assert {500, 501} <= k._win.locked
    for load in (80, 95, 40):           # a game comes and goes: as it was
        k.check(load, 5 * MB)
    assert len(k._win.locked) == 302 and k._win.allowed


def test_started_on_a_full_pc_it_keeps_what_windows_left():
    k = keeper(set(range(100)))
    assert k.check(80, 5 * MB) == keepram.CHECK_S
    assert not k._win.locked            # not cut down yet: can't tell what's in use
    assert k.check(80, MB // 2) == keepram.HELD_S
    assert k._win.locked == set(range(100))
    k._win.pages |= {500, 501}          # read back from the disk since
    k.check(90, MB // 2)
    assert {500, 501} <= k._win.locked


@pytest.mark.parametrize("gb, mb", [(None, 96), (4, 96), (6, 122), (8, 160), (64, 160)])
def test_its_share_of_the_pcs_memory_is_small(gb, mb):
    assert keepram.share_mb(gb and gb << 30) == mb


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
def test_windows_really_keeps_it():
    """The real calls, in a process of its own."""
    code = textwrap.dedent("""
        import ctypes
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
        k.check(50, 1)
        held = k._held
        print(round(k.held_mb), locked(held) == len(held))
        empty = ctypes.WinDLL("psapi").EmptyWorkingSet
        empty.argtypes = (ctypes.c_void_p,)
        empty(ctypes.c_void_p(-1))   # what a "memory cleaner" does to every program
        print(locked(held) == len(held))
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60, cwd=Path(__file__).resolve().parents[2])
    mb, all_locked, still = out.stdout.split()
    assert 20 <= int(mb) <= 64 and all_locked == "True", out.stderr
    assert still == "True"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' memory calls")
def test_a_freed_page_does_not_keep_its_neighbours_out():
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
        assert k32.VirtualFree(at + 3 * 4096, 4096, 0x4000)   # give one page back
        assert len(w.lock(pages)) == 7
        info = np.zeros(16, np.uint64)
        info[0::2] = pages
        assert query(ctypes.c_void_p(-1), info.ctypes.data, info.nbytes)
        print(int(np.count_nonzero(info[1::2] & np.uint64(1 << 22))))
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60, cwd=Path(__file__).resolve().parents[2])
    assert out.stdout.strip() == "7", out.stdout + out.stderr
