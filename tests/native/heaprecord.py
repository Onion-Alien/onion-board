"""What a full crash dump of a damaged heap (0xC0000374) says, as text (CI's test jobs).

heapdump.cpp leaves the dumps. A full one holds all of the worker's memory and this repo is
public, so it's read on the runner and deleted: only this text is kept, with the bytes of the
damaged block and its neighbours, withheld where they look like a token.

    python tests/native/heaprecord.py <folder with full dumps> <folder for the texts>
"""
from __future__ import annotations

import mmap
import re
import struct
import subprocess
import sys
import time
from bisect import bisect_right
from pathlib import Path

import numpy as np

CDB = Path(r"C:\Program Files (x86)\Windows Kits\10\Debuggers\x64\cdb.exe")
CDB_S = 150          # (it fetches Windows' symbols)
AROUND = 256         # bytes shown on each side
LOOK_BACK = 1 << 17  # how far before the damaged block its neighbour may start
SECRET = re.compile(rb"gh[pousr]_\w|github_pat_|eyJ[\w-]{8}|x-access-token|"
                    rb"(?i:authorization:|bearer )")
FAILURES = ("internal", "unknown", "generic", "entry corruption", "multiple entries corruption",
            "virtual block corruption", "buffer overrun", "buffer underrun",
            "block not busy (freed twice?)", "invalid argument", "invalid allocation type",
            "usage after free", "cross heap operation", "freelists corruption",
            "list entry corruption", "lfh bitmap mismatch (freed twice?)")


class Dump:
    """A MiniDumpWithFullMemory file, 64-bit."""

    def __init__(self, path: Path):
        with open(path, "rb") as f:
            self.raw = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        n, at = struct.unpack_from("<II", self.raw, 8)
        streams = {}
        for k in range(n):
            kind, _size, rva = struct.unpack_from("<III", self.raw, at + 12 * k)
            streams[kind] = rva
        self.modules = []     # (base, end, name)
        at = streams[4]
        for k in range(struct.unpack_from("<I", self.raw, at)[0]):
            base, size, _sum, _time, name = struct.unpack_from("<QIIII", self.raw, at + 4 + 108 * k)
            length = struct.unpack_from("<I", self.raw, name)[0]
            text = self.raw[name + 4:name + 4 + length].decode("utf-16-le", "replace")
            self.modules.append((base, base + size, text.rsplit("\\", 1)[-1]))
        self.ranges = []      # (start, end, where it is in the file)
        count, where = struct.unpack_from("<QQ", self.raw, streams[9])
        for k in range(count):
            start, size = struct.unpack_from("<QQ", self.raw, streams[9] + 16 + 16 * k)
            self.ranges.append((start, start + size, where))
            where += size
        self.ranges.sort()
        self.starts = [r[0] for r in self.ranges]
        at = streams[6]
        self.thread = struct.unpack_from("<I", self.raw, at)[0]
        self.code = struct.unpack_from("<I", self.raw, at + 8)[0]
        self.params = struct.unpack_from("<15Q", self.raw, at + 40)
        context = struct.unpack_from("<I", self.raw, at + 164)[0]
        self.rsp = struct.unpack_from("<Q", self.raw, context + 0x98)[0]
        self.stacks = []      # (start, end, thread)
        at = streams[3]
        for k in range(struct.unpack_from("<I", self.raw, at)[0]):
            tid = struct.unpack_from("<I", self.raw, at + 4 + 48 * k)[0]
            start, size = struct.unpack_from("<QI", self.raw, at + 4 + 48 * k + 24)
            self.stacks.append((start, start + size, tid))
        self.type_type = self._type_type()

    def read(self, at: int, n: int) -> bytes:
        """Up to n bytes at an address (fewer where the memory ends, b"" where there's none)."""
        k = bisect_right(self.starts, at) - 1
        if k < 0 or at >= self.ranges[k][1]:
            return b""
        start, end, where = self.ranges[k]
        return self.raw[where + at - start:where + min(at + n, end) - start]

    def word(self, at: int) -> int:
        b = self.read(at, 8)
        return int.from_bytes(b, "little") if len(b) == 8 else 0

    def module(self, at: int) -> str:
        for base, end, name in self.modules:
            if base <= at < end:
                return f"{name}+0x{at - base:x}"
        return ""

    # -------------------------------------------------------------- Python's objects
    def _type_type(self) -> int:
        """PyType_Type's address, from python3XX.dll's exports."""
        for base, _end, name in self.modules:
            if not re.fullmatch(r"python3\d+\.dll", name, re.I):
                continue
            pe = base + struct.unpack("<I", self.read(base + 0x3C, 4))[0]
            table = base + struct.unpack("<I", self.read(pe + 24 + 112, 4))[0]
            count = struct.unpack("<I", self.read(table + 24, 4))[0]
            funcs, names, ords = struct.unpack("<III", self.read(table + 28, 12))
            for k in range(count):
                at = base + struct.unpack("<I", self.read(base + names + 4 * k, 4))[0]
                if self.read(at, 12) == b"PyType_Type\0":
                    o = struct.unpack("<H", self.read(base + ords + 2 * k, 2))[0]
                    return base + struct.unpack("<I", self.read(base + funcs + 4 * o, 4))[0]
        return 0

    def python_type(self, at: int) -> str:
        """The type's name, if a Python object starts here."""
        if at % 8 or not self.type_type:
            return ""
        kind = self.word(at + 8)
        meta = kind
        for _ in range(3):   # (its type's type is `type`, or a metaclass whose type is)
            meta = self.word(meta + 8) if meta and meta % 8 == 0 else 0
            if meta == self.type_type:
                name = self.read(self.word(kind + 24), 80).split(b"\0")[0]
                return name.decode("ascii") if re.fullmatch(rb"[\w.<>]+", name) else ""
        return ""

    def holder(self, at: int) -> str:
        """What the memory at an address belongs to, as far as it can be told."""
        if name := self.module(at):
            return name
        for start, end, tid in self.stacks:
            if start <= at < end:
                return f"the stack of thread {tid}"
        for back in range(8, 520, 8):
            if name := self.python_type(at - back):
                return f"a Python object of type {name}, {back} bytes in"
        for back in range(0, 1032, 8):   # a C++ object starts with a pointer into its DLL
            if name := self.module(self.word(at - back)):
                return f"something with a pointer to {name}, {back} bytes before"
        return "memory not recognised"

    def pointers(self, low: int, high: int) -> dict[int, list[int]]:
        """Every pointer into low..high: {what it points at: [where the pointers are]}."""
        found: dict[int, list[int]] = {}
        for start, end, where in self.ranges:
            skip = -start % 8
            count = (end - start - skip) // 8
            for a in range(0, count, 1 << 22):   # (32 MB at a time)
                n = min(count - a, 1 << 22)
                x = np.frombuffer(self.raw, "<u8", n, where + skip + 8 * a)
                for k in np.flatnonzero((x >= low) & (x < high)):
                    found.setdefault(int(x[k]), []).append(start + skip + 8 * (a + int(k)))
        return found


def secret(raw: bytes) -> bool:
    """Something in it looks like a token, in plain or in Windows' two-byte text."""
    return bool(SECRET.search(raw) or SECRET.search(raw.replace(b"\0", b"")))


def _bytes(d: Dump, at: int, n: int) -> list[str]:
    raw = d.read(at, n)
    if secret(d.read(at - 64, n + 128) or raw):
        return ["  (withheld: looks like a token)"]
    out = []
    for k in range(0, len(raw), 16):
        row = raw[k:k + 16]
        text = "".join(chr(c) if 32 <= c < 127 else "." for c in row)
        told = [d.module(int.from_bytes(row[j:j + 8], "little")) for j in range(0, len(row), 8)]
        named = " ".join(filter(None, told))
        pairs = row.hex(" ")
        out.append(f"  {at + k:016x}  {pairs:<47}  {text:<16}  {named}")
    return out or ["  (not in the dump)"]


def _held(d: Dump, places: list[int]) -> list[str]:
    known = sorted(((d.holder(p), p) for p in places[:200]), key=lambda h: (
        "Python object" not in h[0], "not recognised" in h[0]))
    out = [f"    pointer at {p:016x}: {who}" for who, p in known[:12]]
    return out + ([f"    ...and {len(places) - 12} more"] if len(places) > 12 else [])


def record(path: Path) -> tuple[str, int]:
    """(the text, the damaged block's address or 0)"""
    d = Dump(path)
    out = [f"{path.name}: exception 0x{d.code:08x} in thread {d.thread}, "
           f"{path.stat().st_size / 1e6:.0f} MB of memory read"]
    info = d.params[0]       # ntdll's HEAP_FAILURE_INFORMATION
    kind = int.from_bytes(d.read(info + 8, 4), "little")
    heap, block = d.word(info + 0x10), d.word(info + 0x18)
    before, after = d.word(info + 0x38), d.word(info + 0x40)
    out += [f"Windows says: {FAILURES[kind] if kind < len(FAILURES) else kind}",
            f"  heap {heap:x}, block {block:x}, before it {before:x}, after it {after:x}",
            "", "Found by (ntdll's own note of the calls, innermost first):"]
    calls = [d.module(d.word(info + k)) for k in range(0x48, 0x48 + 40 * 8, 8)]
    out += [f"  {c}" for c in calls if c] or ["  (none)"]
    if d.read(block, 16):
        user = block + 16    # (a block's address is its header's, 16 bytes before its memory)
        near = d.pointers(block - LOOK_BACK, user + 1)
        out += ["", f"THE DAMAGED BLOCK, memory at {user:x}. Pointers to it:"]
        out += _held(d, near.get(user, [])) or ["    (none left)"]
        out += ["", f"Its header and first bytes, from {block:x}:"] + _bytes(d, block, AROUND)
        # what's before it: the nearest address below that's pointed at from outside itself
        starts = [(a, [p for p in near[a] if not a <= p < user]) for a in sorted(near, reverse=True)
                  if a < block and a % 16 == 0]
        # (first the one Windows names: a stale pointer can be to the middle of a block)
        starts.sort(key=lambda s: s[0] != before + 16)
        out += ["", "WHAT IS BEFORE IT (an overrun comes from here): Windows' last good "
                "block, then the nearest first:"]
        shown = [(a, held) for a, held in starts if held][:8]
        for a, held in shown:
            named = " (the last good block, Windows says)" if a == before + 16 else ""
            out += [f"  memory at {a:x}, {block - a} bytes before the header{named}"]
            out += _held(d, held)
        if not shown:
            out += ["  (nothing points there: freed, or held in a way this doesn't see)"]
        out += ["", "The bytes before it:"] + _bytes(d, block - AROUND, AROUND)
        for a, _held_by in shown[:1]:
            out += ["", f"The first bytes at {a:x}:"] + _bytes(d, a - 16, AROUND)
    out += ["", "Python objects named on the crashing thread's stack, innermost first "
            "(some are left over from earlier calls):"]
    end = next((e for s, e, t in d.stacks if t == d.thread), d.rsp)
    seen: dict[str, int] = {}
    for at in range(d.rsp, min(end, d.rsp + (1 << 16)), 8):
        name = d.python_type(d.word(at))
        if name and name not in seen:
            seen[name] = at - d.rsp
    out += [f"  +0x{k:x}  {name}" for name, k in list(seen.items())[:60]]
    return "\n".join(out) + "\n", block


def debugger(path: Path, block: int) -> str:
    """Every thread's native stack, and what Windows' debugger makes of the heap."""
    if not CDB.exists():
        return "(no debugger here)\n"
    steps = [".symfix C:\\symbols", ".reload",
             ".echo === (python313, Qt and PySide give out no names: theirs here are only the "
             "nearest exported one, right when the +0x is small)",
             ".echo === the crashing thread", ".ecxr", "kn 80",
             ".echo === every thread", "~*kn 60"]
    if block:
        steps += [".echo === the damaged block", f"!heap -x {block:x}",
                  ".echo === the block before it", f"!heap -x {block - 8:x}"]
    # (the slow ones last: a worker near the end of its run has over 1 GB)
    steps += [".echo === the heap", "!heap -s", ".echo === verdict", "!analyze -v", "q"]
    script = path.with_suffix(".cdb")
    script.write_text("\n".join(steps), encoding="ascii")
    log = path.with_suffix(".log")
    try:
        subprocess.run([str(CDB), "-z", str(path), "-logo", str(log), "-cf", str(script)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=CDB_S)
        end = ""
    except subprocess.TimeoutExpired:   # (what it got to is kept)
        end = "\n(the debugger was stopped: too slow)\n"
    text = log.read_text("utf-8", "replace") if log.exists() else "(the debugger said nothing)\n"
    return text + end


def main(full: Path, out: Path) -> None:
    for path in sorted(full.glob("*.dmp")):
        t0 = time.monotonic()
        block, text = 0, ""
        try:
            text, block = record(path)
        except Exception as e:  # noqa: BLE001 - the debugger's part is still worth having
            text = f"{path.name}: couldn't be read: {type(e).__name__}: {e}\n"
        # what we know is kept before the slow part
        kept = out / f"{path.stem}.txt"
        kept.write_text(text, encoding="utf-8")
        print(text)
        more = debugger(path, block)
        if secret(more.encode()):
            more = "(withheld: something in it looks like a token)\n"
        kept.write_text(f"{text}\n{more}\n(read in {time.monotonic() - t0:.0f} s)\n",
                        encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
