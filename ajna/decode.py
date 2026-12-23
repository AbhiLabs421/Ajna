"""Make sense of the bytes a proxy shows you.

    /decode 1f 8b 08 00 ...            a hex dump pasted from anywhere
    /decode H4sIAAAAAAAA...             base64
    /decode @capture.bin                a file

Echo Mirage, Burp's raw tab and Wireshark all hand you bytes. Half the time
they are not the message -- they are a wrapper around it, and often several:
base64 around gzip around JSON is ordinary, and each layer on its own looks
like noise. The usual reaction is to assume the payload is encrypted or
proprietary and give up on it, when it was three `zlib.decompress` calls away.

So this peels. Each layer is named as it comes off, because knowing that a
body was gzip matters even when the JSON inside is what you wanted, and it
stops at the first thing it cannot open -- saying what it looks like rather
than guessing. What it will not do is claim. A format is reported only when
its own header says so, and anything unrecognised is shown as a hexdump with
its shape described, which is more useful than a wrong name.
"""

import binascii
import json
import re
import string

MAX_LAYERS = 12
PRINTABLE = set(bytes(string.printable[:-5], "ascii"))


# --- getting the bytes in ---------------------------------------------------

def from_text(text):
    """Bytes out of whatever was pasted.

    Hex dumps arrive in every shape -- `48 54 54 50`, `4854 5450`, with an
    offset column, with an ASCII gutter on the right. The gutter is the
    awkward one: its letters are valid hex characters, so a naive strip
    silently doubles the data. Lines are therefore read one at a time and a
    trailing run of non-hex is dropped with it.
    """
    stripped = text.strip()
    if not stripped:
        return b"", "empty"

    hexed = _as_hex(stripped)
    if hexed is not None:
        return hexed, "hex"

    packed = re.sub(r"\s+", "", stripped)
    for name, alphabet in (("base64", r"^[A-Za-z0-9+/=]+$"),
                           ("base64url", r"^[A-Za-z0-9_\-=]+$")):
        if re.match(alphabet, packed) and plausibly_base64(packed):
            try:
                import base64
                raw = (base64.b64decode(packed + "=" * (-len(packed) % 4))
                       if name == "base64" else
                       base64.urlsafe_b64decode(packed + "=" * (-len(packed) % 4)))
                if raw:
                    return raw, name
            except Exception:                                   # noqa: BLE001
                pass

    return stripped.encode("utf-8", "surrogateescape"), "text"


def plausibly_base64(packed):
    """Is this base64, or is it just words?

    Every letter of English is a valid base64 character, so "hellothere"
    decodes happily into nonsense and gets reported as base64 -- exactly the
    confident wrong answer this file exists to avoid. Real base64 gives
    itself away: its length is a multiple of four, or it carries padding, or
    it mixes cases and digits the way prose does not.
    """
    if len(packed) < 8:
        return False
    if packed.endswith("="):
        return True                     # prose does not carry padding

    # A multiple of four was tried first and was not enough: "please decode
    # this" packs to sixteen characters and sailed through. What separates
    # them is the alphabet actually used -- base64 of real bytes reaches for
    # digits and capitals within a few characters, and lower-case English
    # prose never does.
    return (len(packed) % 4 == 0
            and any(c.isdigit() for c in packed)
            and any(c.isupper() for c in packed)
            and any(c.islower() for c in packed))


def _as_hex(text):
    """A hex dump, or None. Offsets and ASCII gutters removed."""
    out = bytearray()
    saw = False
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        # `0000  48 54 54 50  HTTP` -- drop the offset, then the gutter.
        line = re.sub(r"^[0-9a-fA-F]{4,8}[:\s]\s", " ", line)
        pairs = re.findall(r"\b[0-9a-fA-F]{2}\b", line)
        if len(pairs) < 2:
            return None
        # The gutter is text, so it breaks the run of two-character groups.
        # Everything after a group longer than two characters is dropped.
        cut = re.split(r"\b[0-9a-fA-F]{3,}\b|[^0-9a-fA-F\s]", line)[0]
        pairs = re.findall(r"\b[0-9a-fA-F]{2}\b", cut)
        if not pairs:
            return None
        out += binascii.unhexlify("".join(pairs))
        saw = True
    return bytes(out) if saw else None


# --- what is this? ----------------------------------------------------------

def looks_like(raw):
    """A name for these bytes, from their own header. Never a guess."""
    if not raw:
        return "empty"
    if raw[:2] == b"\x1f\x8b":
        return "gzip"
    if raw[:3] == b"BZh":
        return "bzip2"
    if raw[:6] == b"\xfd7zXZ\x00":
        return "xz"
    if raw[:1] == b"\x78" and raw[1:2] in (b"\x01", b"\x5e", b"\x9c", b"\xda"):
        return "zlib"
    if raw[:4] == b"\xac\xed\x00\x05":
        return "java-serialized"
    if raw[:1] == b"\x16" and raw[1:2] == b"\x03":
        return "tls-record"
    if raw[:4] == b"PK\x03\x04":
        return "zip"
    if raw[:2] == b"\x30\x82" or raw[:2] == b"\x30\x81":
        return "der"
    if raw[:4] == b"\x89PNG":
        return "png"
    if raw[:1] == b"\x00" and len(raw) > 8 and raw[:3] == b"\x00\x00\x00":
        return "length-prefixed"
    return ""


def is_mostly_text(raw, threshold=0.85):
    if not raw:
        return False
    good = sum(1 for byte in raw if byte in PRINTABLE)
    return good / len(raw) >= threshold


def is_utf16(raw):
    """Text with a null between every letter. Common from Windows programs
    and unreadable in a hexdump until you know."""
    if len(raw) < 8 or len(raw) % 2:
        return False
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return True
    nulls = sum(1 for byte in raw[1::2] if byte == 0)
    return nulls / (len(raw) // 2) > 0.8


def as_json(raw):
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:                                           # noqa: BLE001
        return None


# --- protobuf, without a schema ---------------------------------------------

def protobuf_fields(raw):
    """Field numbers, wire types and values, or None if it does not parse.

    A schema is not needed to read the shape. Field 3 holding 12 bytes is
    often all you wanted to know, and this is the format most likely to be
    dismissed as "encrypted" when it is simply not text.
    """
    fields, at = [], 0
    while at < len(raw):
        key, at = _varint(raw, at)
        if key is None:
            return None
        number, wire = key >> 3, key & 7
        if number == 0:
            return None
        if wire == 0:
            value, at = _varint(raw, at)
            if value is None:
                return None
            fields.append((number, "varint", value))
        elif wire == 2:
            length, at = _varint(raw, at)
            if length is None or at + length > len(raw):
                return None
            chunk = raw[at:at + length]
            at += length
            shown = (chunk.decode("utf-8") if is_mostly_text(chunk)
                     else "%d bytes" % len(chunk))
            fields.append((number, "bytes", shown))
        elif wire == 5:
            if at + 4 > len(raw):
                return None
            fields.append((number, "fixed32", int.from_bytes(
                raw[at:at + 4], "little")))
            at += 4
        elif wire == 1:
            if at + 8 > len(raw):
                return None
            fields.append((number, "fixed64", int.from_bytes(
                raw[at:at + 8], "little")))
            at += 8
        else:
            return None
    return fields or None


def _varint(raw, at):
    value, shift = 0, 0
    while at < len(raw):
        byte = raw[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, at
        shift += 7
        if shift > 63:
            return None, at
    return None, at


# --- peeling ----------------------------------------------------------------

def unwrap(raw):
    """Take one layer off, or return None. (bytes, what it was)."""
    import base64
    import bz2
    import gzip
    import lzma
    import zlib

    kind = looks_like(raw)
    try:
        if kind == "gzip":
            return gzip.decompress(raw), "gzip"
        if kind == "zlib":
            return zlib.decompress(raw), "zlib"
        if kind == "bzip2":
            return bz2.decompress(raw), "bzip2"
        if kind == "xz":
            return lzma.decompress(raw), "xz"
    except Exception:                                           # noqa: BLE001
        return None

    if is_utf16(raw):
        try:
            return raw.decode("utf-16", "strict").encode("utf-8"), "utf-16"
        except Exception:                                       # noqa: BLE001
            pass

    if is_mostly_text(raw):
        text = raw.decode("utf-8", "replace").strip()

        # A JWT is three base64url parts; the middle one is the payload and
        # is what anybody looking at a login actually wants.
        if re.fullmatch(r"[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]*",
                        text):
            body = text.split(".")[1]
            try:
                return (base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)),
                        "jwt payload")
            except Exception:                                   # noqa: BLE001
                pass

        if "%" in text and re.search(r"%[0-9a-fA-F]{2}", text):
            import urllib.parse
            widened = urllib.parse.unquote_plus(text)
            if widened != text:
                return widened.encode("utf-8"), "url-encoded"

        packed = re.sub(r"\s+", "", text)
        if (re.fullmatch(r"[A-Za-z0-9+/=]+", packed)
                and plausibly_base64(packed)):
            try:
                inner = base64.b64decode(packed + "=" * (-len(packed) % 4))
                if inner and (looks_like(inner) or is_mostly_text(inner)):
                    return inner, "base64"
            except Exception:                                   # noqa: BLE001
                pass

    return None


def peel(raw, limit=MAX_LAYERS):
    """Every layer, outermost first. Returns (layers, the innermost bytes)."""
    layers = []
    for _ in range(limit):
        step = unwrap(raw)
        if step is None:
            break
        raw, name = step
        layers.append(name)
    return layers, raw


# --- saying what was found --------------------------------------------------

def hexdump(raw, limit=256):
    lines = []
    for offset in range(0, min(len(raw), limit), 16):
        chunk = raw[offset:offset + 16]
        gutter = "".join(chr(b) if b in PRINTABLE and b >= 32 else "."
                         for b in chunk)
        lines.append("  %04x  %-47s  %s"
                     % (offset, " ".join("%02x" % b for b in chunk), gutter))
    if len(raw) > limit:
        lines.append("  ... %d more bytes" % (len(raw) - limit))
    return lines


def explain(text_or_bytes):
    """The whole answer for one blob, as lines to print."""
    if isinstance(text_or_bytes, bytes):
        raw, how = text_or_bytes, "raw"
    else:
        raw, how = from_text(text_or_bytes)

    lines = ["%d bytes in, read as %s" % (len(raw), how)]
    layers, inner = peel(raw)
    if layers:
        lines.append("peeled: " + " -> ".join(layers))
    lines.append("")

    parsed = as_json(inner)
    if parsed is not None:
        lines.append("JSON:")
        for line in json.dumps(parsed, indent=2)[:4000].splitlines():
            lines.append("  " + line)
        return lines

    fields = protobuf_fields(inner)
    if fields and not is_mostly_text(inner):
        lines.append("protobuf, no schema needed to read the shape:")
        for number, wire, value in fields[:40]:
            lines.append("  field %-3d %-8s %s" % (number, wire, value))
        return lines

    if is_mostly_text(inner):
        lines.append("text:")
        for line in inner.decode("utf-8", "replace")[:4000].splitlines()[:60]:
            lines.append("  " + line)
        return lines

    kind = looks_like(inner)
    lines.append("not decoded%s" % (" -- looks like %s" % kind if kind else ""))
    if not kind:
        lines.append("nothing here identifies itself. It may be encrypted, or")
        lines.append("a format with no header. The bytes as they are:")
    lines.extend(hexdump(inner))
    return lines
