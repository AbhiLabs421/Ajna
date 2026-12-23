"""PNG reading and writing on the standard library alone.

Pillow is not available to ajna and never will be — the whole project is one
`python` away from working on a machine nobody prepared. PNG is the format
worth doing by hand: `zlib` already ships with Python, and everything on top
of it is chunk parsing plus five per-row filters.

What is supported: bit depth 8 and 16, colour types 0 (grey), 2 (RGB),
3 (palette), 4 (grey+alpha) and 6 (RGBA), all five filters, and Adam7
interlacing. 16-bit samples are reduced to 8, and alpha is composited onto
white — the synthesiser works in RGB and there is no honest way to match
patches across transparency.

The decoder is checked pixel-for-pixel against Pillow in
`bench/png_conformance.py`. Writing your own decoder and declaring it correct
because the picture looked fine is how the wrong Paeth predictor survives.
"""

import struct
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"

# 255 // (2**depth - 1): turns a low-depth grey sample into an 8-bit level.
LOW_DEPTH_SCALE = {1: 255, 2: 85, 4: 17}

# colour type -> samples per pixel
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}

# Adam7: (x offset, y offset, x step, y step) for each of the seven passes.
ADAM7 = (
    (0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
    (0, 2, 2, 2), (1, 0, 2, 2), (0, 1, 1, 1),
)


class PngError(Exception):
    pass


class Image:
    """Width, height, and one bytearray of 8-bit RGB triples.

    One flat buffer rather than nested rows: the synthesiser indexes it
    millions of times, and in Python every level of nesting is another
    bounds check and another object dereference per access.
    """

    __slots__ = ("width", "height", "pixels")

    def __init__(self, width, height, pixels=None):
        self.width = width
        self.height = height
        if pixels is None:
            pixels = bytearray(width * height * 3)
        self.pixels = pixels

    def __repr__(self):
        return "Image(%dx%d)" % (self.width, self.height)

    def get(self, x, y):
        i = (y * self.width + x) * 3
        return self.pixels[i], self.pixels[i + 1], self.pixels[i + 2]

    def set(self, x, y, r, g, b):
        i = (y * self.width + x) * 3
        self.pixels[i] = r
        self.pixels[i + 1] = g
        self.pixels[i + 2] = b

    def copy(self):
        return Image(self.width, self.height, bytearray(self.pixels))


def _unfilter(data, height, row_bytes, bpp):
    """Undo the per-row filters, in place, on the raw scanline block.

    The five filters are defined against the *reconstructed* bytes to the
    left and above, not the filtered ones, so this has to run in order and
    cannot be vectorised away. `previous` starts as zeros, which is what the
    spec means by the row above the first one.
    """
    out = bytearray(height * row_bytes)
    previous = bytearray(row_bytes)
    pos = 0
    for y in range(height):
        filter_type = data[pos]
        pos += 1
        row = bytearray(data[pos:pos + row_bytes])
        pos += row_bytes

        if filter_type == 0:
            pass
        elif filter_type == 1:                       # Sub
            for i in range(bpp, row_bytes):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif filter_type == 2:                       # Up
            for i in range(row_bytes):
                row[i] = (row[i] + previous[i]) & 0xFF
        elif filter_type == 3:                       # Average
            for i in range(bpp):
                row[i] = (row[i] + (previous[i] >> 1)) & 0xFF
            for i in range(bpp, row_bytes):
                row[i] = (row[i] + ((row[i - bpp] + previous[i]) >> 1)) & 0xFF
        elif filter_type == 4:                       # Paeth
            for i in range(bpp):
                row[i] = (row[i] + previous[i]) & 0xFF
            for i in range(bpp, row_bytes):
                a = row[i - bpp]
                b = previous[i]
                c = previous[i - bpp]
                p = a + b - c
                pa = p - a
                if pa < 0:
                    pa = -pa
                pb = p - b
                if pb < 0:
                    pb = -pb
                pc = p - c
                if pc < 0:
                    pc = -pc
                if pa <= pb and pa <= pc:
                    pred = a
                elif pb <= pc:
                    pred = b
                else:
                    pred = c
                row[i] = (row[i] + pred) & 0xFF
        else:
            raise PngError("unknown row filter %d" % filter_type)

        out[y * row_bytes:(y + 1) * row_bytes] = row
        previous = row
    return out


def _expand_bits(row, width, depth, channels):
    """Widen sub-byte samples (1, 2, 4 bits) to one sample per byte."""
    out = bytearray(width * channels)
    per_byte = 8 // depth
    mask = (1 << depth) - 1
    total = width * channels
    for i in range(total):
        byte = row[i // per_byte]
        shift = 8 - depth * (i % per_byte + 1)
        out[i] = (byte >> shift) & mask
    return out


def _to_rgb(samples, width, colour, depth, palette, transparent):
    """One decoded scanline of samples -> RGB bytes, alpha over white."""
    out = bytearray(width * 3)
    if colour == 3:
        entries = len(palette) // 3
        for x in range(width):
            index = samples[x]
            if index >= entries:
                # Out of range is not fatal. Encoders do write files whose
                # PLTE is shorter than the largest index used — Pillow writes
                # one, and reads it back as black. A decoder that raises here
                # fails on a file every other decoder opens.
                continue
            out[x * 3] = palette[index * 3]
            out[x * 3 + 1] = palette[index * 3 + 1]
            out[x * 3 + 2] = palette[index * 3 + 2]
            if transparent is not None and index < len(transparent):
                a = transparent[index]
                if a != 255:
                    for c in range(3):
                        v = out[x * 3 + c]
                        out[x * 3 + c] = (v * a + 255 * (255 - a) + 127) // 255
        return out

    if colour == 0:
        for x in range(width):
            v = samples[x]
            out[x * 3] = out[x * 3 + 1] = out[x * 3 + 2] = v
    elif colour == 2:
        for x in range(width):
            out[x * 3] = samples[x * 3]
            out[x * 3 + 1] = samples[x * 3 + 1]
            out[x * 3 + 2] = samples[x * 3 + 2]
    elif colour == 4:
        for x in range(width):
            v, a = samples[x * 2], samples[x * 2 + 1]
            v = (v * a + 255 * (255 - a) + 127) // 255
            out[x * 3] = out[x * 3 + 1] = out[x * 3 + 2] = v
    elif colour == 6:
        for x in range(width):
            a = samples[x * 4 + 3]
            for c in range(3):
                v = samples[x * 4 + c]
                out[x * 3 + c] = (v * a + 255 * (255 - a) + 127) // 255
    else:
        raise PngError("unsupported colour type %d" % colour)
    return out


def _reduce16(raw, count):
    """Take the high byte of each 16-bit sample."""
    return bytearray(raw[i * 2] for i in range(count))


def _decode_pass(data, width, height, colour, depth, palette, transparent):
    """Decode one non-interlaced block of scanlines into an Image."""
    if width == 0 or height == 0:
        return Image(max(width, 0), max(height, 0), bytearray())

    channels = CHANNELS[colour]
    bits = width * channels * depth
    row_bytes = (bits + 7) // 8
    bpp = max(1, (channels * depth) // 8)

    flat = _unfilter(data, height, row_bytes, bpp)
    image = Image(width, height)
    for y in range(height):
        row = flat[y * row_bytes:(y + 1) * row_bytes]
        if depth < 8:
            samples = _expand_bits(row, width, depth, channels)
            if colour != 3:
                # Grey at depth 1, 2 or 4 carries values 0..1, 0..3, 0..15.
                # They are fractions of full white, not 8-bit levels: depth 1
                # means black and *white*, not black and almost-black. Palette
                # samples are indices and must not be touched.
                samples = bytearray(v * LOW_DEPTH_SCALE[depth] for v in samples)
        elif depth == 16:
            samples = _reduce16(row, width * channels)
        else:
            samples = row
        rgb = _to_rgb(samples, width, colour, depth, palette, transparent)
        image.pixels[y * width * 3:(y + 1) * width * 3] = rgb
    return image


def decode(blob):
    """Bytes of a PNG file -> Image."""
    if not blob.startswith(SIGNATURE):
        raise PngError("not a PNG file")

    pos = len(SIGNATURE)
    width = height = depth = colour = interlace = None
    palette = b""
    transparent = None
    idat = []

    while pos + 8 <= len(blob):
        length, kind = struct.unpack(">I4s", blob[pos:pos + 8])
        pos += 8
        body = blob[pos:pos + length]
        pos += length + 4          # skip the CRC

        if kind == b"IHDR":
            (width, height, depth, colour,
             _compress, _filter, interlace) = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            if colour == 3:
                transparent = bytearray(body) + bytearray(
                    b"\xff" * max(0, len(palette) // 3 - len(body)))
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break

    if width is None:
        raise PngError("no IHDR chunk")
    if depth not in (1, 2, 4, 8, 16):
        raise PngError("unsupported bit depth %d" % depth)
    if colour not in CHANNELS:
        raise PngError("unsupported colour type %d" % colour)
    if colour == 3 and not palette:
        raise PngError("palette image with no PLTE chunk")

    data = zlib.decompress(b"".join(idat))

    if not interlace:
        return _decode_pass(data, width, height, colour, depth,
                            palette, transparent)

    # Adam7: seven separately filtered sub-images, woven back together.
    image = Image(width, height)
    channels = CHANNELS[colour]
    offset = 0
    for x0, y0, xs, ys in ADAM7:
        pass_w = (width - x0 + xs - 1) // xs
        pass_h = (height - y0 + ys - 1) // ys
        if pass_w <= 0 or pass_h <= 0:
            continue
        row_bytes = (pass_w * channels * depth + 7) // 8
        take = pass_h * (row_bytes + 1)
        sub = _decode_pass(data[offset:offset + take], pass_w, pass_h,
                           colour, depth, palette, transparent)
        offset += take
        for y in range(pass_h):
            for x in range(pass_w):
                r, g, b = sub.get(x, y)
                image.set(x0 + x * xs, y0 + y * ys, r, g, b)
    return image


def read(path):
    with open(path, "rb") as fh:
        return decode(fh.read())


def _chunk(kind, body):
    return (struct.pack(">I", len(body)) + kind + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))


def encode(image, level=6):
    """Image -> bytes of an 8-bit RGB PNG.

    Every row is written with the Up filter where it helps and None where it
    does not, chosen by the sum-of-absolute-differences heuristic the spec
    suggests. Two filters rather than five: the other three cost more Python
    time than they save file size, and this runs on the output of a
    synthesiser, not on a photograph.
    """
    width, height, pixels = image.width, image.height, image.pixels
    stride = width * 3
    raw = bytearray()
    previous = bytearray(stride)
    for y in range(height):
        row = pixels[y * stride:(y + 1) * stride]
        up = bytearray((row[i] - previous[i]) & 0xFF for i in range(stride))
        if sum(v if v < 128 else 256 - v for v in up) < \
           sum(v if v < 128 else 256 - v for v in row):
            raw.append(2)
            raw += up
        else:
            raw.append(0)
            raw += row
        previous = row

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (SIGNATURE + _chunk(b"IHDR", header)
            + _chunk(b"IDAT", zlib.compress(bytes(raw), level))
            + _chunk(b"IEND", b""))


def write(path, image, level=6):
    with open(path, "wb") as fh:
        fh.write(encode(image, level))
    return path
