"""A small MP4 writer: one H.264 track, one AAC or Opus track, nothing else.

The browser compresses the frames and the sound; this puts them in a file any
player opens. The index is written first, so a video starts before it has
finished downloading.
"""

import struct

MARK = b"ajna-video"          # in the file's own header, so ajna knows its videos


def _box(kind, *parts):
    body = b"".join(parts)
    return struct.pack(">I", len(body) + 8) + kind + body


def _full(kind, flags, *parts):
    return _box(kind, struct.pack(">I", flags), *parts)


def _u32(*values):
    return struct.pack(">%dI" % len(values), *values)


def _u16(*values):
    return struct.pack(">%dH" % len(values), *values)


_MATRIX = _u32(0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)


def _descriptor(tag, body):
    return bytes([tag, 0x80, 0x80, 0x80, len(body)]) + body


def _track(number, kind, scale, step, sizes, entry, header, offsets, ms, keys=None, size=(0, 0)):
    count = len(sizes)
    table = [_full(b"stsd", 0, _u32(1), entry), _full(b"stts", 0, _u32(1, count, step)),
             _full(b"stsc", 0, _u32(1, 1, 1, 1)), _full(b"stsz", 0, _u32(0, count), _u32(*sizes)),
             _full(b"stco", 0, _u32(count), _u32(*offsets))]
    if keys:
        table.append(_full(b"stss", 0, _u32(len(keys)), _u32(*keys)))
    loud = 0 if kind == b"vide" else 0x100
    return _box(b"trak",
                _full(b"tkhd", 3, _u32(0, 0, number, 0, ms, 0, 0), _u16(0, 0, loud, 0), _MATRIX,
                      _u32(size[0] << 16, size[1] << 16)),
                _box(b"mdia", _full(b"mdhd", 0, _u32(0, 0, scale, count * step), _u16(0x55C4, 0)),
                     _full(b"hdlr", 0, _u32(0), kind, _u32(0, 0, 0), MARK + b"\0"),
                     _box(b"minf", header, _box(b"dinf", _full(b"dref", 0, _u32(1), _full(b"url ", 1))),
                          _box(b"stbl", *table))))


def _sound_entry(audio):
    head = b"\0" * 6 + _u16(1) + _u32(0, 0) + _u16(audio["channels"], 16, 0, 0) + _u32(audio["rate"] << 16)
    described = bytes(audio["desc"])
    if audio["codec"] == "opus":
        # The browser hands over an OpusHead, whose numbers are little-endian.
        skip, rate, gain = struct.unpack("<HIh", described[10:18])
        return _box(b"Opus", head, _box(b"dOps", struct.pack(">BBHIhB", 0, described[9], skip, rate, gain, 0)))
    stream = _descriptor(3, _u16(2) + b"\0" + _descriptor(4, b"\x40\x15\0\0\0" + _u32(128000, 128000)
                                                         + _descriptor(5, described)) + _descriptor(6, b"\x02"))
    return _box(b"mp4a", head, _full(b"esds", 0, stream))


def write(path, meta, blob):
    """Write `blob` (all video chunks, then all audio chunks) as an MP4."""
    video, audio, fps = meta["video"], meta["audio"], meta["fps"]
    if len(blob) != sum(video["sizes"]) + sum(audio["sizes"]) or not video["sizes"] or not video.get("desc"):
        raise ValueError("the browser sent an incomplete video")
    width, height, step = meta["w"], meta["h"], audio["step"]
    picture = _box(b"avc1", b"\0" * 6, _u16(1), b"\0" * 16, _u16(width, height), _u32(0x480000, 0x480000, 0),
                   _u16(1), b"\0" * 32, _u16(24), b"\xff\xff", _box(b"avcC", bytes(video["desc"])))
    ms = int(len(video["sizes"]) * 1000 / fps)
    order, heard = [], 0                    # each frame, then the sound that goes with it
    for i in range(len(video["sizes"])):
        order.append((0, i))
        while heard < len(audio["sizes"]) and heard * step / audio["rate"] <= (i + 1) / fps:
            order.append((1, heard))
            heard += 1
    starts, at = ([], []), 0
    for which, sizes in enumerate((video["sizes"], audio["sizes"])):
        for size in sizes:
            starts[which].append(at)
            at += size
    sizes = (video["sizes"], audio["sizes"][:heard])

    def index(base):
        offsets = ([], [])
        for which, i in order:
            offsets[which].append(base)
            base += sizes[which][i]
        tracks = [_track(1, b"vide", fps * 512, 512, sizes[0], picture, _full(b"vmhd", 1, b"\0" * 8),
                         offsets[0], ms, video["keys"], (width, height))]
        if heard:
            tracks.append(_track(2, b"soun", audio["rate"], step, sizes[1], _sound_entry(audio),
                                 _full(b"smhd", 0, b"\0" * 4), offsets[1], ms))
        return _box(b"moov", _full(b"mvhd", 0, _u32(0, 0, 1000, ms, 0x10000), _u16(0x100, 0), _u32(0, 0),
                                   _MATRIX, b"\0" * 24, _u32(3)), *tracks)

    head = _box(b"ftyp", b"isom", _u32(512), b"isomiso2avc1mp41")
    base = len(head) + len(index(0)) + 8
    with open(path, "wb") as fh:
        fh.write(head + index(base) + _u32(sum(map(sum, sizes)) + 8) + b"mdat")
        view = memoryview(blob)
        for which, i in order:
            fh.write(view[starts[which][i]:starts[which][i] + sizes[which][i]])


def is_ours(path):
    """True if ajna made the video at `path` (so it may be replaced)."""
    try:
        with open(path, "rb") as fh:
            return MARK in fh.read(4096)
    except OSError:
        return False
