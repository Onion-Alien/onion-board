"""Reading a sound file a piece at a time and getting exactly what one read of it gives.

python-soundfile seeks to where it already is after every read. In an MP3 that loses
audio: a frame may use data kept in the frames before it, and after a seek libsndfile
(1.2.2) starts too few frames early to have it, so those frames come out silent. Files
with small frames (low bitrates, quiet or plain sounds) had a short hole at every piece.
"""
from __future__ import annotations

import soundfile as sf

# Read and thrown away before where an MP3 is seeked to. A frame reaches back at most 511
# bytes: about 9 frames of 1152 at the lowest bitrates, 23 of 576 in the low-rate kinds.
RUN_UP = 16 * 1152


class SoundReader(sf.SoundFile):
    """A sf.SoundFile to read from, in pieces and from anywhere in the file."""

    _reading = False   # in read(): soundfile doesn't seek in a file that says it can't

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
