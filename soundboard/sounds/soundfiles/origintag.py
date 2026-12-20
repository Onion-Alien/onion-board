"""Where a sound came from (sourceinfo), kept inside its own audio file: the info goes
where the file goes, and the Sounds folder has nothing in it but sounds.

ONIONBOARD_SOURCE holds every field as JSON (what `read` gives back). For music players
and Explorer's Properties the same info goes in the usual tags too: the video's title as
Title, the channel as Artist, the upload date as Year and Subtitle, the site as Publisher,
the link as the comment, the channel's link as Author URL, the views as Group description
and the day it was added as Encoded by. One thing a tag: Properties shows one short line
of each, so a comment with all of it in is cut off after the title. A tag the
file already has (a title or comment of its own) is never replaced, and taking the info out
takes out only what was put in. Everything else in the file stays byte for byte.

  MP3              ID3v2.3 / 2.4 at the start
  FLAC             its Vorbis comment block
  OGG, Opus        the comment packet (Vorbis, Opus)
  WAV, AIFF        an "id3 " / "ID3 " chunk

MP3, WAV and AIFF can also be given a cover picture (write_cover): the pad's picture.

Other formats (m4a, wma, video) and files laid out in a way this doesn't know are left
alone: Unsupported. A file is never changed in place: the new one is written beside it and
takes its name once it's whole, so a crash or a full disk leaves the old one as it was.
Disk work: never on the UI thread."""
from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import struct
import uuid
from pathlib import Path
from typing import BinaryIO, Literal

from soundboard.i18n import _
from soundboard.sounds.saving import retry_locked

log = logging.getLogger(__name__)

KEY = "ONIONBOARD_SOURCE"
TMP = ".tagging"            # "Song.mp3.tagging-1a2b": never an audio extension
MAX_HEAD = 64 << 20         # tags (pictures too) bigger than this: left alone


class Unsupported(ValueError):
    """A format, or a layout, whose tags this can't change safely."""


def can_hold(path: str | Path) -> bool:
    return Path(path).suffix.lower() in _KINDS


def read(path: str | Path) -> dict:
    """The fields kept in the file, as they were written (sourceinfo.clean them), or {}."""
    try:
        with open(path, "rb") as f:
            text = _kind(path)(f).text
        got = json.loads(text) if text else {}
    except (OSError, ValueError, struct.error, IndexError):
        return {}
    return got if isinstance(got, dict) else {}


def write(path: str | Path, src: dict, wait_s: float = 1.0) -> None:
    """Put `src` in the file ({}: take it out). Raises Unsupported or OSError (in use,
    read-only, disk full), the file being as it was then. `wait_s`: how long a file
    something has open for a moment (a scanner) is tried again."""
    text = json.dumps(src, separators=(",", ":")) if src else ""   # (ASCII only)
    _rewrite(Path(path), lambda was: None if _same(was.text, src)
             else (text, str(src.get("link", ""))), wait_s)


def write_cover(path: str | Path, jpeg: bytes, wait_s: float = 1.0) -> None:
    """Give an MP3 (or a WAV / AIFF) a cover picture, the one its pad shows, for music
    players and Explorer. A file with a picture of its own keeps it. Raises Unsupported
    (other formats) or OSError, the file being as it was then."""
    def change(was):
        if not isinstance(was, (_Mp3, _Chunks)):
            raise Unsupported(f"no cover in a {Path(path).suffix} file")
        if not jpeg or was.tag.has_cover:
            return None
        was.tag.cover = jpeg
        return was.text, _link(was.text)
    _rewrite(Path(path), change, wait_s)


def _rewrite(path: Path, change, wait_s: float) -> None:
    """`change(the parsed file)` gives the (text, link) to save it with, or None: it's
    left as it is. Written beside it, then takes its name."""
    try:
        with open(path, "rb") as f:
            was = _kind(path)(f)
            if (new := change(was)) is None:
                return
            tmp = path.with_name(f"{path.name}{TMP}-{uuid.uuid4().hex[:4]}")
            try:
                with open(tmp, "xb") as out:
                    was.save(out, *new)
                st = os.fstat(f.fileno())
                os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
    except (struct.error, IndexError) as e:
        raise Unsupported(f"{path.name}: damaged") from e
    try:
        retry_locked(lambda: os.replace(tmp, path), wait_s)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _same(text: str, src: dict) -> bool:
    try:
        return (json.loads(text) if text else {}) == src
    except ValueError:
        return False


def bytes_without(path: str | Path) -> bytes:
    """The file's bytes with where it came from taken out (a sound shared with strangers)."""
    try:
        with open(path, "rb") as f:
            was, out = _kind(path)(f), io.BytesIO()
            if was.text:
                was.save(out, "", "")
                return out.getvalue()
    except (ValueError, struct.error, IndexError):   # no tags this could have put there
        pass
    return Path(path).read_bytes()


class _Ends(io.RawIOBase):
    """Written to: keeps how much, the first `part` bytes and the last `part` after them."""

    def __init__(self, part: int):
        super().__init__()
        self.part, self.size, self.first, self.last = part, 0, b"", b""

    def write(self, data) -> int:
        n = self.part - len(self.first)
        self.first += data[:n]
        self.last = (self.last + data[n:])[-self.part:]
        self.size += len(data)
        return len(data)


def ends_without(path: Path, part: int) -> tuple[int, bytes, bytes] | None:
    """(size, first `part` bytes, last `part` bytes) the file would have without where it
    came from in it; None: it has none in it."""
    try:
        with open(path, "rb") as f:
            was, ends = _kind(path)(f), _Ends(part)
            if not was.text:
                return None
            was.save(ends, "", "")
            return ends.size, ends.first, ends.last
    except (ValueError, struct.error, IndexError):
        return None


def carry(old: str | Path, new: str | Path) -> None:
    """Give `new`, made from `old`'s audio, what `old` keeps. Best effort."""
    if src := read(old):
        try:
            write(new, src)
        except (OSError, ValueError):
            log.info("couldn't carry where %s came from over", old, exc_info=True)


def _copy(f: BinaryIO, out: BinaryIO, start: int, size: int | None = None) -> None:
    f.seek(start)
    if size is None:
        shutil.copyfileobj(f, out, 1 << 20)
        return
    while size > 0:
        block = f.read(min(size, 1 << 20))
        if not block:
            raise Unsupported("cut short")
        out.write(block)
        size -= len(block)


def _exactly(f: BinaryIO, n: int) -> bytes:
    if not 0 <= n <= MAX_HEAD:
        raise Unsupported("too big")
    data = f.read(n)
    if len(data) != n:
        raise Unsupported("cut short")
    return data


# --------------------------------------------------------------------------- ID3v2

def _sync(n: int) -> bytes:
    return bytes((n >> s) & 0x7F for s in (21, 14, 7, 0))


def _unsync(b: bytes) -> int:
    if any(x & 0x80 for x in b):
        raise Unsupported("a bad ID3 size")
    return b[0] << 21 | b[1] << 14 | b[2] << 7 | b[3]


_FRAME = re.compile(rb"[A-Z][A-Z0-9]{3}")


class _Id3:
    """An ID3v2 tag's frames, kept as they are (b"" makes a new one)."""

    def __init__(self, tag: bytes = b""):
        self.version, self.frames, self.cover = 3, [], b""   # cover: a JPEG to add
        self.v1: set[bytes] = set()   # what an ID3v1 tag at the end already names
        if not tag:
            return
        self.version, flags = tag[3], tag[5]
        # 2.2, and whole-tag unsynchronisation / extended headers / footers, are rare
        if self.version not in (3, 4) or flags:
            raise Unsupported(f"ID3v2.{self.version}, flags {flags:#x}")
        at, end = 10, 10 + _unsync(tag[6:10])
        while at + 10 <= end and tag[at]:
            size = (_unsync(tag[at + 4:at + 8]) if self.version == 4
                    else int.from_bytes(tag[at + 4:at + 8], "big"))
            if at + 10 + size > end or not _FRAME.fullmatch(tag[at:at + 4]):
                raise Unsupported("a bad ID3 frame")
            self.frames.append(tag[at:at + 10 + size])
            at += 10 + size
        if any(tag[at:end]):   # more than padding (sizes written wrong, as some programs do)
            raise Unsupported("a bad ID3 tag")

    @property
    def text(self) -> str:
        head = b"\0" + KEY.encode() + b"\0"
        return next((fr[10 + len(head):].decode("latin-1") for fr in self.frames
                     if fr[:4] == b"TXXX" and fr[10:].startswith(head)), "")

    @property
    def has_cover(self) -> bool:
        return any(fr[:4] == b"APIC" for fr in self.frames)

    def _frame(self, name: bytes, body: bytes) -> bytes:
        size = _sync(len(body)) if self.version == 4 else len(body).to_bytes(4, "big")
        return name + size + b"\0\0" + body

    def _comment(self, link: str) -> bytes:
        try:
            return self._frame(b"COMM", b"\0eng\0" + link.encode("latin-1"))
        except UnicodeEncodeError:   # UTF-16: what both versions read
            return self._frame(b"COMM", b"\1eng\xff\xfe\0\0" + link.encode("utf-16"))

    def _text_frame(self, name: bytes, value: str) -> bytes:
        try:
            return self._frame(name, b"\0" + value.encode("latin-1"))
        except UnicodeEncodeError:   # UTF-16: what both versions read
            return self._frame(name, b"\1\xff\xfe" + value.encode("utf-16-le"))

    def _ours(self, src: dict) -> list[bytes]:
        """The usual frames written for `src` (_shown)."""
        v = _shown(src)
        out = []
        for name, key in ((b"TIT2", "title"), (b"TPE1", "artist"), (b"TPUB", "publisher"),
                          (b"TIT3", "uploaded"), (b"TIT1", "views"), (b"TENC", "added")):
            if v.get(key):
                out.append(self._text_frame(name, v[key]))
        if v.get("date"):   # 2.3 has the year alone; 2.4 the whole date
            out.append(self._text_frame(b"TDRC", v["date"]) if self.version == 4
                       else self._text_frame(b"TYER", v["date"][:4]))
        for name, key in ((b"WOAS", "link"), (b"WOAR", "artist_link")):
            if v.get(key):
                try:
                    out.append(self._frame(name, v[key].encode("latin-1")))
                except UnicodeEncodeError:
                    pass
        if v.get("comment"):
            try:
                out.append(self._frame(b"COMM", b"\0eng\0" + v["comment"].encode("latin-1")))
            except UnicodeEncodeError:
                out.append(self._frame(b"COMM", b"\1eng\xff\xfe\0\0\xff\xfe"
                                       + v["comment"].encode("utf-16-le")))
        return out

    def made(self, text: str, link: str) -> bytes:
        """The whole tag, with `text` (and the usual frames for it) in it ("": without);
        b"" when empty."""
        old_src = _src(self.text)
        old, gone, said = _link(self.text), set(self._ours(old_src)), _said(old_src)
        marks = [old.encode("latin-1", "ignore"), old.encode("utf-16-le")] if old else []
        frames = [fr for fr in self.frames
                  if not (fr[:4] == b"TXXX" and fr[10:].startswith(b"\0" + KEY.encode() + b"\0"))
                  and fr not in gone
                  # our comment, written by an older version or in another language
                  and not (fr[:4] == b"COMM" and any(m and m in fr for m in marks))
                  and not any(fr[:4] == name and (v.encode() in fr or v.encode("utf-16-le") in fr)
                              for name, v in ((b"TIT3", said["uploaded"]), (b"TIT1", said["views"]),
                                              (b"TENC", said["added"])) if v)]
        if text:
            frames.append(self._frame(b"TXXX", b"\0" + KEY.encode() + b"\0" + text.encode()))
            have = {fr[:4] for fr in frames} | self.v1
            if have & {b"TYER", b"TDRC"}:
                have |= {b"TYER", b"TDRC"}
            ours = self._ours(_src(text))
            frames += [fr for fr in ours if fr[:4] not in have]
            if not any(fr[:4] == b"COMM" for fr in frames) and link:
                frames.append(self._comment(link))
        if self.cover and not self.has_cover:   # the front cover (picture type 3)
            frames.append(self._frame(b"APIC", b"\0image/jpeg\0\x03\0" + self.cover))
        body = b"".join(frames)
        return b"ID3" + bytes((self.version, 0, 0)) + _sync(len(body)) + body if body else b""


def _link(text: str) -> str:
    """The link in a stored ONIONBOARD_SOURCE (the comment written with it)."""
    try:
        return str(json.loads(text).get("link", "")) if text else ""
    except (ValueError, AttributeError):
        return ""


def _src(text: str) -> dict:
    try:
        got = json.loads(text) if text else {}
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def _said(src: dict) -> dict[str, str]:
    """The bare values _shown puts a label before: the same in every language, so a file
    tagged while the app was in another one is still cleaned."""
    views = src.get("views")
    return {"uploaded": str(src.get("uploaded") or ""), "added": str(src.get("added") or ""),
            "views": f"{views:,}" if isinstance(views, int) else ""}


def _shown(src: dict) -> dict[str, str]:
    """The usual tags for a stored source. "uploaded", "views" and "added" say what they
    are ("Uploaded: 2021-09-13"), as the tags they go in are named after something else."""
    from soundboard.sounds.soundfiles import sourceinfo   # (it imports this module)
    src = sourceinfo.clean(src)
    if not src:
        return {}
    out = {"title": src.get("title", ""), "artist": src.get("channel", ""),
           "date": src.get("uploaded", ""), "publisher": sourceinfo.site_name(src),
           "link": src.get("link", ""), "artist_link": src.get("channel_link", ""),
           "comment": sourceinfo.short_link(src.get("link", ""))}
    said, label = _said(src), {"uploaded": _("Uploaded"), "views": _("Views"),
                               "added": _("Added")}
    if said["views"]:
        said["views"] = _("{n} (when added)", n=said["views"])
    out |= {k: f"{label[k]}: {v}" for k, v in said.items() if v}
    return {k: v for k, v in out.items() if v}


class _Mp3:
    def __init__(self, f: BinaryIO):
        self.f, self.audio, tag = f, 0, b""
        head = f.read(10)
        if head[:3] == b"ID3":
            tag = head + _exactly(f, _unsync(head[6:10]))
            self.audio = len(tag)
        self.tag = _Id3(tag)
        f.seek(self.audio)
        if f.read(3) == b"ID3":
            raise Unsupported("two ID3 tags")
        size = os.fstat(f.fileno()).st_size
        if size >= self.audio + 128:   # an ID3v1 tag: its title, artist... count as the file's own
            f.seek(size - 128)
            v1 = f.read(128)
            if v1[:3] == b"TAG":
                self.tag.v1 = {name for name, at, n in (
                    (b"TIT2", 3, 30), (b"TPE1", 33, 30), (b"TYER", 93, 4), (b"COMM", 97, 28))
                    if v1[at:at + n].strip(b"\0 ")}
        self.text = self.tag.text

    def save(self, out: BinaryIO, text: str, link: str) -> None:
        out.write(self.tag.made(text, link))
        _copy(self.f, out, self.audio)


class _Chunks:
    """WAV (RIFF) and AIFF (FORM): an ID3 tag in a chunk of its own, at the end."""

    def __init__(self, f: BinaryIO):
        self.f = f
        head = _exactly(f, 12)
        if head[:4] == b"RIFF" and head[8:] == b"WAVE":
            self.order: Literal["little", "big"] = "little"
            self.name = b"id3 "
        elif head[:4] == b"FORM" and head[8:] in (b"AIFF", b"AIFC"):
            self.order, self.name = "big", b"ID3 "
        else:   # RF64, or not what its name says
            raise Unsupported("not a plain WAV or AIFF")
        self.head = head
        size = os.fstat(f.fileno()).st_size
        if 8 + int.from_bytes(head[4:8], self.order) not in (size, size - 1):
            raise Unsupported("its size doesn't add up")
        self.keep: list[tuple[int, int]] = []   # (where, how long): the other chunks
        tag, at = b"", 12
        while at + 8 <= size:
            f.seek(at)
            h = f.read(8)
            n = int.from_bytes(h[4:], self.order)
            if at + 8 + n > size:
                raise Unsupported("a bad chunk")
            if h[:4].lower() == b"id3 ":
                if tag:
                    raise Unsupported("two ID3 tags")
                tag = _exactly(f, n)
                if tag[:3] != b"ID3":
                    raise Unsupported("a bad ID3 chunk")
            else:
                self.keep.append((at, 8 + n))
            at += 8 + n + (n & 1)
        self.tag = _Id3(tag)
        self.text = self.tag.text

    def save(self, out: BinaryIO, text: str, link: str) -> None:
        tag = self.tag.made(text, link)
        total = (4 + sum(n + (n & 1) for _at, n in self.keep)
                 + (8 + len(tag) + (len(tag) & 1) if tag else 0))
        if total >= 1 << 32:
            raise Unsupported("no room in a WAV this long")
        out.write(self.head[:4] + total.to_bytes(4, self.order) + self.head[8:])
        for at, n in self.keep:
            _copy(self.f, out, at, n)
            out.write(b"\0" * (n & 1))
        if tag:
            out.write(self.name + len(tag).to_bytes(4, self.order) + tag
                      + b"\0" * (len(tag) & 1))


# --------------------------------------------------------------------------- Vorbis comments

class _Comments:
    """The comment list FLAC, Vorbis and Opus share; `tail` is whatever follows it."""

    def __init__(self, data: bytes):
        n = int.from_bytes(data[:4], "little")
        self.vendor, at = data[4:4 + n], 4 + n
        count, at = struct.unpack_from("<I", data, at)[0], at + 4
        self.items: list[bytes] = []
        for _i in range(count):
            n, at = struct.unpack_from("<I", data, at)[0], at + 4
            if at + n > len(data):
                raise Unsupported("bad comments")
            self.items.append(data[at:at + n])
            at += n
        self.tail = data[at:]

    @property
    def text(self) -> str:
        return next((v for k, v in map(self._split, self.items) if k == KEY), "")

    @staticmethod
    def _split(item: bytes) -> tuple[str, str]:
        k, _eq, v = item.decode("utf-8", "replace").partition("=")
        return k.upper(), v

    @staticmethod
    def _ours(src: dict) -> list[bytes]:
        v = _shown(src)
        return [f"{k}={v[key]}".encode() for k, key in (
            ("TITLE", "title"), ("ARTIST", "artist"), ("DATE", "date"),
            ("ORGANIZATION", "publisher"), ("CONTACT", "link"), ("COMMENT", "comment"),
            ("SUBTITLE", "uploaded"), ("GROUPING", "views"), ("ENCODED-BY", "added"))
            if v.get(key)]

    def made(self, text: str, link: str) -> bytes:
        old, gone = _link(self.text), set(self._ours(_src(self.text)))
        said = _said(_src(self.text))
        ours = (("SUBTITLE", said["uploaded"]), ("GROUPING", said["views"]),
                ("ENCODED-BY", said["added"]))
        items = [i for i in self.items if self._split(i)[0] != KEY and i not in gone
                 and not any(v and self._split(i)[0] == k and v in self._split(i)[1]
                             for k, v in ours)
                 and not (old and self._split(i)[0] in ("COMMENT", "DESCRIPTION")
                          and old in self._split(i)[1])]
        if text:
            items.append(f"{KEY}={text}".encode())
            have = {self._split(i)[0] for i in items}
            if "DESCRIPTION" in have:
                have.add("COMMENT")
            items += [i for i in self._ours(_src(text)) if self._split(i)[0] not in have]
            if not any(self._split(i)[0] in ("COMMENT", "DESCRIPTION") for i in items) and link:
                items.append(f"COMMENT={link}".encode())
        return b"".join((struct.pack("<I", len(self.vendor)), self.vendor,
                         struct.pack("<I", len(items)),
                         *(struct.pack("<I", len(i)) + i for i in items), self.tail))


class _Flac:
    def __init__(self, f: BinaryIO):
        self.f = f
        if _exactly(f, 4) != b"fLaC":
            raise Unsupported("not a plain FLAC")
        self.blocks: list[tuple[int, bytes]] = []
        self.comments, last = None, False
        while not last:
            h = _exactly(f, 4)
            last, kind = bool(h[0] & 0x80), h[0] & 0x7F
            data = _exactly(f, int.from_bytes(h[1:], "big"))
            if kind == 4 and self.comments is None:
                self.comments = _Comments(data)
            self.blocks.append((kind, data))
        self.audio = f.tell()
        self.text = self.comments.text if self.comments else ""

    def save(self, out: BinaryIO, text: str, link: str) -> None:
        new = (self.comments or _Comments(struct.pack("<II", 0, 0))).made(text, link)
        blocks, done = [], False
        for kind, data in self.blocks:
            if kind == 4 and not done:
                data, done = new, True
            blocks.append((kind, data))
        if not done:
            blocks.insert(1, (4, new))   # (the stream info stays first)
        out.write(b"fLaC")
        for i, (kind, data) in enumerate(blocks):
            if len(data) >= 1 << 24:
                raise Unsupported("comments too long")
            out.write(bytes((kind | (0x80 if i == len(blocks) - 1 else 0),))
                      + len(data).to_bytes(3, "big") + data)
        _copy(self.f, out, self.audio)


def _crc_table() -> list[int]:
    out = []
    for i in range(256):
        r = i << 24
        for _b in range(8):
            r = (r << 1 ^ 0x04C11DB7 if r & 0x80000000 else r << 1) & 0xFFFFFFFF
        out.append(r)
    return out


_CRC = _crc_table()


def _ogg_crc(data: bytes) -> int:
    r = 0
    for b in data:
        r = (r << 8 & 0xFFFFFFFF) ^ _CRC[r >> 24 ^ b]
    return r


class _Ogg:
    """Vorbis and Opus. The header packets after the first are laid out again over the
    same number of pages, so no page of audio changes (each has its number in it)."""

    def __init__(self, f: BinaryIO):
        self.f = f
        first, segs, data = self._page()
        if data.startswith(b"\x01vorbis"):
            self.magic, want = b"\x03vorbis", 2   # comments, then the codebooks
        elif data.startswith(b"OpusHead"):
            self.magic, want = b"OpusTags", 1
        else:
            raise Unsupported("not Vorbis or Opus")
        self.start = f.tell()
        self.serial = first[14:18]
        self.numbers: list[bytes] = []
        self.packets: list[bytes] = []
        part = b""
        while len(self.packets) < want:
            head, segs, data = self._page()
            if head[14:18] != self.serial:
                raise Unsupported("more than one stream")
            self.numbers.append(head[18:22])
            at = 0
            for s in segs:
                part += data[at:at + s]
                at += s
                if s < 255:
                    self.packets.append(part)
                    part = b""
            if len(part) > MAX_HEAD:
                raise Unsupported("too big")
        if len(self.packets) != want or part:
            raise Unsupported("audio on a header page")
        self.audio = f.tell()
        if not self.packets[0].startswith(self.magic):
            raise Unsupported("no comments where they belong")
        self.comments = _Comments(self.packets[0][len(self.magic):])
        self.text = self.comments.text

    def _page(self) -> tuple[bytes, bytes, bytes]:
        head = _exactly(self.f, 27)
        if head[:5] != b"OggS\0":
            raise Unsupported("not an Ogg page")
        segs = _exactly(self.f, head[26])
        return head, segs, _exactly(self.f, sum(segs))

    def save(self, out: BinaryIO, text: str, link: str) -> None:
        packets = [self.magic + self.comments.made(text, link), *self.packets[1:]]
        lacing = b"".join(b"\xff" * (len(p) // 255) + bytes((len(p) % 255,)) for p in packets)
        data, n = b"".join(packets), len(self.numbers)
        if not n <= len(lacing) <= 255 * n:
            raise Unsupported("the comments need another page")
        _copy(self.f, out, 0, self.start)
        at, carried = 0, False
        for i, number in enumerate(self.numbers):
            take = min(255, len(lacing) - (n - 1 - i))
            segs, lacing = lacing[:take], lacing[take:]
            size = sum(segs)
            ends = any(s < 255 for s in segs)   # (a page no packet ends on has no position)
            head = (b"OggS\0" + bytes((int(carried),))
                    + (b"\0" if ends else b"\xff") * 8 + self.serial + number)
            carried = segs[-1] == 255
            rest = bytes((len(segs),)) + segs + data[at:at + size]
            out.write(head + struct.pack("<I", _ogg_crc(head + b"\0\0\0\0" + rest)) + rest)
            at += size
        _copy(self.f, out, self.audio)


_KINDS = {".mp3": _Mp3, ".flac": _Flac, ".ogg": _Ogg, ".opus": _Ogg,
          ".wav": _Chunks, ".aiff": _Chunks, ".aif": _Chunks}


def _kind(path: str | Path):
    kind = _KINDS.get(Path(path).suffix.lower())
    if kind is None:
        raise Unsupported(f"no tags in a {Path(path).suffix} file")
    return kind
