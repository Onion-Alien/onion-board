"""Reading a sound file a piece at a time and getting exactly what one read of it gives.

python-soundfile seeks to where it already is after every read. In an MP3 that loses
audio: a frame may use data kept in the frames before it, and after a seek libsndfile
(1.2.2) starts too few frames early to have it, so those frames come out silent. Files
with small frames (low bitrates, quiet or plain sounds) had a short hole at every piece.

libsndfile also reads an MP3 frame by frame, ~80 small reads for a second of song. While
other programs keep the drive busy each one that isn't in Windows' file cache waits its
turn, and a second of song could take longer than a second to read. BlockFile reads the
file in big blocks and a block ahead, so one wait is worth many seconds of song.
"""
from __future__ import annotations

import os

import soundfile as sf

# Read and thrown away before where an MP3 is seeked to. A frame reaches back at most 511
# bytes: about 9 frames of 1152 at the lowest bitrates, 23 of 576 in the low-rate kinds.
RUN_UP = 16 * 1152


BLOCK = 512 * 1024   # read at once: ~30 s of a 128 kbps MP3, ~13 s of a 320 kbps one
BLOCKS = 3           # held at most: where it plays, the one after, and the seek index's


class BlockFile:
    """A file read in blocks of BLOCK bytes, the last few kept: what libsndfile reads a
    song through (sf_open_virtual), one thread at a time. A read that fails reads as the
    end of the file, as in libsndfile's own."""

    def __init__(self, path):
        self._f = open(path, "rb", buffering=0)   # noqa: SIM115 - closed by close()
        self.size = os.fstat(self._f.fileno()).st_size
        self._at = 0
        self._blocks: dict[int, bytes] = {}   # number -> bytes, the last used one last

    def close(self) -> None:
        self._blocks.clear()
        self._f.close()

    def _block(self, k: int) -> bytes:
        b = self._blocks.pop(k, None)
        if b is None:
            try:
                self._f.seek(k * BLOCK)
                b = self._f.read(BLOCK)
            except (OSError, ValueError):
                return b""
            if not b:   # (cut short since: asked again next time)
                return b""
            while len(self._blocks) >= BLOCKS:
                del self._blocks[next(iter(self._blocks))]
        self._blocks[k] = b
        return b

    def ahead(self) -> None:
        """The block it's at and the one after read in now, if they aren't."""
        for k in (self._at // BLOCK, self._at // BLOCK + 1):
            if k * BLOCK < self.size:
                self._block(k)

    # ---- what soundfile asks of a file
    def tell(self) -> int:
        return self._at

    def seek(self, offset: int, whence: int = 0) -> int:
        self._at = max(0, offset + (0, self._at, self.size)[whence])
        return self._at

    def readinto(self, out) -> int:
        view = memoryview(out).cast("B")
        done = 0
        while done < len(view) and self._at < self.size:
            k, off = divmod(self._at, BLOCK)
            part = self._block(k)[off:off + len(view) - done]
            if not part:
                break
            view[done:done + len(part)] = part
            done += len(part)
            self._at += len(part)
        return done

    def read(self, n: int = -1) -> bytes:
        out = bytearray(max(0, self.size - self._at) if n < 0 else n)
        return bytes(out[:self.readinto(out)])


class SoundReader(sf.SoundFile):
    """A sf.SoundFile to read from, in pieces and from anywhere in the file."""

    _reading = False   # in read(): soundfile doesn't seek in a file that says it can't
    _blocks: BlockFile | None = None

    @classmethod
    def in_blocks(cls, path) -> SoundReader:
        """The file at `path` read through a BlockFile: for a song read as it plays."""
        blocks = BlockFile(path)
        try:
            f = cls(blocks)
        except sf.LibsndfileError:   # (some it knows only by the name's ending)
            blocks.close()
            return cls(path)
        except BaseException:
            blocks.close()
            raise
        f._blocks = blocks
        return f

    def ahead(self) -> None:
        """Opened in_blocks: the next of the file read in now."""
        if self._blocks is not None:
            self._blocks.ahead()

    def close(self):
        try:
            super().close()
        finally:
            if self._blocks is not None:
                self._blocks.close()

    def __init__(self, file):
        super().__init__(file)
        self._run_up = RUN_UP if self.subtype.startswith("MPEG_LAYER") else 0
        if self._run_up:
            super().seek(0)   # as sf.read does: without it the last bit is rounded apart

    def seekable(self) -> bool:
        return not self._reading and super().seekable()

    def read(self, frames=-1, *args, **kwargs):
        # (soundfile's own limit needs a file it can seek: the same one, made here. Not
        # with a fill_value, which asks for frames past the end)
        if super().seekable() and (frames < 0 or kwargs.get("fill_value") is None):
            left = self.frames - self.tell()
            frames = left if frames < 0 else min(frames, left)
        self._reading = True
        try:
            return super().read(frames, *args, **kwargs)
        finally:
            self._reading = False

    def pieces(self, n: int):
        """From here to the end as float32 (frames, channels), n frames at a time. (Not
        blocks(): it repeats old audio at the end of an MP3 shorter than it says.)"""
        while len(x := self.read(n, dtype="float32", always_2d=True)):
            yield x

    def seek(self, frames, whence=sf.SEEK_SET):
        if whence != sf.SEEK_SET or frames <= 0 or not self._run_up:
            return super().seek(frames, whence)   # (also what tell() is)
        at = super().seek(max(0, frames - self._run_up))
        if at < frames:
            self.read(frames - at, dtype="float32", always_2d=True)
        return self.tell()
