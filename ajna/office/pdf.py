"""PDF text extraction with the standard library.

A PDF is not a text format. It is a set of numbered objects; a page is a
program that paints glyphs at coordinates; and the bytes it paints are codes
into a font, which may or may not say which characters they are. Getting
text out means doing four things, each of which is here:

  1. Find the objects. The cross-reference table is meant to say where they
     are, but it is wrong often enough in files found in the wild that this
     scans for `N G obj` instead, newest definition winning, and also opens
     compressed object streams.
  2. Decode streams: Flate (with PNG/TIFF predictors), LZW, ASCII85,
     ASCIIHex, RunLength; and decrypt them when the file uses the standard
     security handler with no open password (see crypto.py).
  3. Turn codes into characters: the font's ToUnicode map when it has one,
     otherwise its encoding and glyph names.
  4. Put the characters back in reading order. Glyphs are painted in any
     order; they are grouped into lines by baseline and joined left to right,
     with a space wherever the gap between two runs is wider than a fraction
     of the font size.

What it does not do: OCR. A scanned page is a picture of text, and the page
is reported as having images but no text rather than as empty.
"""

import re
import zlib

from . import OfficeError
from .. import capped

MAX_FILE = 200 * 1024 * 1024
MAX_STREAM = 64 * 1024 * 1024
MAX_DEPTH = 12


class PDFError(OfficeError):
    pass


# --- objects -----------------------------------------------------------------

class Name(str):
    """A PDF name (/Type). A str subclass, so dict lookups by "Type" work;
    PDF strings are kept as bytes, so the two never mix."""
    __slots__ = ()


class Op(str):
    """A bare keyword: an operator in a content stream, or true/false/null."""
    __slots__ = ()


class Ref:
    __slots__ = ("num", "gen")

    def __init__(self, num, gen):
        self.num, self.gen = num, gen

    def __eq__(self, other):
        return isinstance(other, Ref) and (self.num, self.gen) == (other.num, other.gen)

    def __hash__(self):
        return hash((self.num, self.gen))

    def __repr__(self):
        return "%d %d R" % (self.num, self.gen)


class Stream:
    __slots__ = ("dict", "raw", "num", "gen", "_data")

    def __init__(self, dic, raw, num=0, gen=0):
        self.dict, self.raw, self.num, self.gen = dic, raw, num, gen
        self._data = None

    def get(self, key, default=None):
        return self.dict.get(key, default)


_DICT_OPEN, _DICT_CLOSE = Op("<<"), Op(">>")
_ARR_OPEN, _ARR_CLOSE = Op("["), Op("]")
_WS = re.compile(rb"(?:[\x00\t\n\x0c\r ]+|%[^\r\n]*)*")
_NUMBER = re.compile(rb"[+-]?(?:\d+\.?\d*|\.\d+)")
_NAME = re.compile(rb"/[^\x00\t\n\x0c\r ()<>\[\]{}/%]*")
_WORD = re.compile(rb"[^\x00\t\n\x0c\r ()<>\[\]{}/%]+")
_HEX = re.compile(rb"<([0-9A-Fa-f\x00\t\n\x0c\r ]*)>")
_STRING_SPECIAL = re.compile(rb"[()\\]")
_ESCAPES = {ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t", ord("b"): b"\b",
            ord("f"): b"\f", ord("("): b"(", ord(")"): b")", ord("\\"): b"\\"}


class Lexer:
    def __init__(self, data, pos=0):
        self.data = data
        self.pos = pos

    def skip(self):
        self.pos = _WS.match(self.data, self.pos).end()

    def token(self):
        """The next token, or None at the end."""
        self.skip()
        data, pos = self.data, self.pos
        if pos >= len(data):
            return None
        ch = data[pos]
        if ch == 0x2F:                                   # /
            m = _NAME.match(data, pos)
            self.pos = m.end()
            raw = m.group(0)[1:]
            if b"#" in raw:
                raw = re.sub(rb"#([0-9A-Fa-f]{2})",
                             lambda x: bytes([int(x.group(1), 16)]), raw)
            return Name(raw.decode("latin-1"))
        if ch in b"0123456789+-.":
            m = _NUMBER.match(data, pos)
            if m:
                self.pos = m.end()
                text = m.group(0)
                if b"." in text:
                    return float(text)
                return int(text)
            self.pos += 1
            return Op(chr(ch))
        if ch == 0x28:                                   # (
            return self._literal()
        if ch == 0x3C:                                   # <
            if data[pos + 1:pos + 2] == b"<":
                self.pos += 2
                return _DICT_OPEN
            m = _HEX.match(data, pos)
            if m:
                self.pos = m.end()
                digits = re.sub(rb"[^0-9A-Fa-f]", b"", m.group(1))
                if len(digits) % 2:
                    digits += b"0"
                return bytes.fromhex(digits.decode("ascii"))
            self.pos += 1
            return Op("<")
        if ch == 0x3E:                                   # >
            if data[pos + 1:pos + 2] == b">":
                self.pos += 2
                return _DICT_CLOSE
            self.pos += 1
            return Op(">")
        if ch in b"[]{}":
            self.pos += 1
            return {0x5B: _ARR_OPEN, 0x5D: _ARR_CLOSE}.get(ch, Op(chr(ch)))
        if ch == 0x29:                                   # stray )
            self.pos += 1
            return Op(")")
        m = _WORD.match(data, pos)
        self.pos = m.end()
        return Op(m.group(0).decode("latin-1"))

    def _literal(self):
        data = self.data
        pos = self.pos + 1
        depth = 1
        out = bytearray()
        while True:
            m = _STRING_SPECIAL.search(data, pos)
            if not m:
                out += data[pos:]
                self.pos = len(data)
                return bytes(out)
            out += data[pos:m.start()]
            ch = data[m.start()]
            pos = m.end()
            if ch == 0x5C:                               # backslash
                nxt = data[pos:pos + 1]
                if not nxt:
                    break
                c = nxt[0]
                if c in _ESCAPES:
                    out += _ESCAPES[c]
                    pos += 1
                elif 0x30 <= c <= 0x37:
                    octal = re.match(rb"[0-7]{1,3}", data[pos:pos + 3]).group(0)
                    out.append(int(octal, 8) & 0xFF)
                    pos += len(octal)
                elif c == 0x0D:
                    pos += 2 if data[pos + 1:pos + 2] == b"\n" else 1
                elif c == 0x0A:
                    pos += 1
                else:
                    out.append(c)
                    pos += 1
            elif ch == 0x28:
                depth += 1
                out.append(ch)
            else:
                depth -= 1
                if depth == 0:
                    break
                out.append(ch)
        self.pos = pos
        return bytes(out)

    def object(self, refs=True, depth=0):
        """Parse one object. Returns (value, ok)."""
        tok = self.token()
        return self._value(tok, refs, depth)

    def _value(self, tok, refs, depth):
        if depth > 64:
            raise PDFError("objects nested too deeply")
        if tok is _DICT_OPEN or tok == "<<" and isinstance(tok, Op):
            result = {}
            while True:
                key = self.token()
                if key is None or (isinstance(key, Op) and key == ">>"):
                    return result
                value = self._value(self.token(), refs, depth + 1)
                if isinstance(key, Name):
                    result[str(key)] = value
        if isinstance(tok, Op) and tok == "[":
            items = []
            while True:
                tok = self.token()
                if tok is None or (isinstance(tok, Op) and tok == "]"):
                    return items
                items.append(self._value(tok, refs, depth + 1))
        if refs and isinstance(tok, int) and not isinstance(tok, bool):
            save = self.pos
            gen = self.token()
            if isinstance(gen, int) and gen >= 0:
                r = self.token()
                if isinstance(r, Op) and r == "R":
                    return Ref(tok, gen)
            self.pos = save
            return tok
        if isinstance(tok, Op):
            if tok == "true":
                return True
            if tok == "false":
                return False
            if tok == "null":
                return None
        return tok


# --- filters -----------------------------------------------------------------

def _flate(data):
    d = zlib.decompressobj()
    try:
        return d.decompress(data, MAX_STREAM)
    except zlib.error:
        pass
    # Damaged or raw deflate: salvage what decodes.
    for wbits in (-15, 31):
        try:
            return zlib.decompressobj(wbits).decompress(data, MAX_STREAM)
        except zlib.error:
            continue
    out = bytearray()
    d = zlib.decompressobj()
    for i in range(0, len(data), 1024):
        try:
            out += d.decompress(data[i:i + 1024])
        except zlib.error:
            break
    return bytes(out)


def _predict(data, parms):
    if not isinstance(parms, dict):
        return data
    predictor = int(parms.get("Predictor", 1) or 1)
    if predictor < 2:
        return data
    colors = int(parms.get("Colors", 1) or 1)
    bpc = int(parms.get("BitsPerComponent", 8) or 8)
    columns = int(parms.get("Columns", 1) or 1)
    bpp = max(1, colors * bpc // 8)
    row_len = (colors * bpc * columns + 7) // 8
    if predictor == 2:
        out = bytearray(data)
        if bpc == 8:
            for start in range(0, len(out), row_len):
                for i in range(start + bpp, min(start + row_len, len(out))):
                    out[i] = (out[i] + out[i - bpp]) & 0xFF
        return bytes(out)
    out = bytearray()
    prev = bytearray(row_len)
    stride = row_len + 1
    for start in range(0, len(data) - stride + 1 if len(data) >= stride else 0, stride):
        kind = data[start]
        row = bytearray(data[start + 1:start + stride])
        if kind == 1:
            for i in range(bpp, row_len):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif kind == 2:
            for i in range(row_len):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif kind == 3:
            for i in range(row_len):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif kind == 4:
            for i in range(row_len):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                row[i] = (row[i] + pred) & 0xFF
        out += row
        prev = row
    return bytes(out)


def _lzw(data, early=1):
    out = bytearray()
    table = [bytes([i]) for i in range(256)] + [b"", b""]
    bits, buf, nbits = 9, 0, 0
    prev = None
    for byte in data:
        buf = (buf << 8) | byte
        nbits += 8
        while nbits >= bits:
            nbits -= bits
            code = (buf >> nbits) & ((1 << bits) - 1)
            if code == 256:
                table = table[:258]
                bits, prev = 9, None
                continue
            if code == 257:
                return bytes(out)
            if prev is None:
                entry = table[code] if code < len(table) else b""
            elif code < len(table):
                entry = table[code]
                table.append(prev + entry[:1])
            else:
                entry = prev + prev[:1]
                table.append(entry)
            out += entry
            prev = entry
            if len(table) + early >= (1 << bits) and bits < 12:
                bits += 1
            if len(out) > MAX_STREAM:
                return bytes(out)
    return bytes(out)


def _a85(data):
    data = re.sub(rb"\s", b"", data)
    if data.startswith(b"<~"):
        data = data[2:]
    end = data.find(b"~>")
    if end >= 0:
        data = data[:end]
    out = bytearray()
    group = []
    for ch in data:
        if ch == ord("z") and not group:
            out += b"\x00\x00\x00\x00"
            continue
        if not 33 <= ch <= 117:
            continue
        group.append(ch - 33)
        if len(group) == 5:
            n = 0
            for g in group:
                n = n * 85 + g
            out += (n & 0xFFFFFFFF).to_bytes(4, "big")
            group = []
    if group:
        missing = 5 - len(group)
        n = 0
        for g in group + [84] * missing:
            n = n * 85 + g
        out += (n & 0xFFFFFFFF).to_bytes(4, "big")[:4 - missing]
    return bytes(out)


def _ahx(data):
    end = data.find(b">")
    digits = re.sub(rb"[^0-9A-Fa-f]", b"", data[:end] if end >= 0 else data)
    if len(digits) % 2:
        digits += b"0"
    return bytes.fromhex(digits.decode("ascii"))


def _rle(data):
    out = bytearray()
    i = 0
    while i < len(data):
        n = data[i]
        if n == 128:
            break
        if n < 128:
            out += data[i + 1:i + 2 + n]
            i += n + 2
        else:
            out += data[i + 1:i + 2] * (257 - n)
            i += 2
    return bytes(out)


_IMAGE_FILTERS = {"DCTDecode", "DCT", "JPXDecode", "CCITTFaxDecode", "CCF",
                  "JBIG2Decode"}


def decode_stream(doc, stream):
    if stream._data is not None:
        return stream._data
    data = stream.raw
    if doc.crypt is not None and stream.num and doc.resolve(stream.get("Type")) != "XRef":
        data = doc.crypt.stream(stream.num, stream.gen, data)
    filters = doc.resolve(stream.get("Filter"))
    parms = doc.resolve(stream.get("DecodeParms") or stream.get("DP"))
    if not isinstance(filters, list):
        filters = [filters] if filters else []
    if not isinstance(parms, list):
        parms = [parms] * len(filters)
    for i, name in enumerate(filters):
        name = str(doc.resolve(name))
        parm = doc.resolve(parms[i]) if i < len(parms) else None
        if name in ("FlateDecode", "Fl"):
            data = _predict(_flate(data), parm)
        elif name in ("LZWDecode", "LZW"):
            early = int(parm.get("EarlyChange", 1)) if isinstance(parm, dict) else 1
            data = _predict(_lzw(data, early), parm)
        elif name in ("ASCII85Decode", "A85"):
            data = _a85(data)
        elif name in ("ASCIIHexDecode", "AHx"):
            data = _ahx(data)
        elif name in ("RunLengthDecode", "RL"):
            data = _rle(data)
        elif name == "Crypt":
            continue
        elif name in _IMAGE_FILTERS:
            data = b""
            break
        else:
            data = b""
            break
    stream._data = data
    return data


# --- the document ------------------------------------------------------------

_OBJ = re.compile(rb"(?<![0-9])(\d{1,10})[\x00\t\n\x0c\r ]+(\d{1,5})[\x00\t\n\x0c\r ]+obj\b")
_STREAM_START = re.compile(rb"stream(\r\n|\n|\r)?")


class Document:
    def __init__(self, path):
        with open(path, "rb") as fh:
            data = capped.read(fh, MAX_FILE)
        if len(data) > MAX_FILE:
            raise PDFError("%s is over %d MB" % (path, MAX_FILE // (1024 * 1024)))
        start = data.find(b"%PDF-")
        if start < 0 or start > 1024:
            raise PDFError("%s is not a PDF (no %%PDF- header)" % path)
        self.path = path
        self.data = data
        self.objects = {}           # num -> (position, value)
        self.crypt = None
        self.trailer = {}
        self._fonts = {}
        self._scan()
        self._object_streams()
        self._find_trailer()
        self._setup_crypt()

    # -- loading ---------------------------------------------------------

    def _scan(self):
        data = self.data
        pos = 0
        while True:
            m = _OBJ.search(data, pos)
            if not m:
                break
            num, gen = int(m.group(1)), int(m.group(2))
            lex = Lexer(data, m.end())
            try:
                value = lex.object()
            except (PDFError, RecursionError, ValueError, IndexError):
                pos = m.end()
                continue
            lex.skip()
            sm = _STREAM_START.match(data, lex.pos)
            if isinstance(value, dict) and sm:
                begin = sm.end()
                length = value.get("Length")
                end = None
                if isinstance(length, int) and 0 <= length <= len(data) - begin:
                    tail = data[begin + length:begin + length + 32]
                    if tail.lstrip(b"\r\n \t\x00").startswith(b"endstream"):
                        end = begin + length
                if end is None:
                    found = data.find(b"endstream", begin)
                    end = found if found >= 0 else len(data)
                    while end > begin and data[end - 1] in b"\r\n":
                        end -= 1
                value = Stream(value, data[begin:end], num, gen)
                after = data.find(b"endstream", end)
                pos = after + 9 if after >= 0 else len(data)
            else:
                pos = lex.pos
            self.objects[num] = (m.start(), gen, value)

    def _object_streams(self):
        for num, (position, _gen, value) in list(self.objects.items()):
            if not isinstance(value, Stream) or value.get("Type") != "ObjStm":
                continue
            # Decrypting needs the trailer, which may itself live here; the
            # stream is decoded lazily, after crypt setup, if encrypted.
            self._pending = getattr(self, "_pending", [])
            self._pending.append((position, value))

    def _expand_object_streams(self):
        for position, stream in getattr(self, "_pending", []):
            try:
                data = decode_stream(self, stream)
                n = int(stream.get("N", 0))
                first = int(stream.get("First", 0))
            except (ValueError, TypeError, PDFError):
                continue
            lex = Lexer(data[:first])
            pairs = []
            for _ in range(n):
                a, b = lex.token(), lex.token()
                if not isinstance(a, int) or not isinstance(b, int):
                    break
                pairs.append((a, b))
            for objnum, offset in pairs:
                existing = self.objects.get(objnum)
                # A definition later in the file is a newer revision.
                if existing and existing[0] > position:
                    continue
                try:
                    value = Lexer(data, first + offset).object()
                except (PDFError, RecursionError, ValueError, IndexError):
                    continue
                self.objects[objnum] = (position, 0, value)
        self._pending = []

    def _find_trailer(self):
        trailer = {}
        for m in re.finditer(rb"trailer[\x00\t\n\x0c\r ]*<<", self.data):
            lex = Lexer(self.data, m.start() + 7)
            try:
                found = lex.object()
            except (PDFError, RecursionError):
                continue
            if isinstance(found, dict):
                merged = dict(found)
                merged.update({k: v for k, v in trailer.items() if k not in found})
                trailer = merged
        # Cross-reference streams carry the trailer keys in their dictionary.
        for _pos, _gen, value in sorted(self.objects.values(), key=lambda v: v[0]):
            if isinstance(value, Stream) and value.get("Type") == "XRef":
                for key in ("Root", "Info", "Encrypt", "ID"):
                    if key in value.dict:
                        trailer[key] = value.dict[key]
        self.trailer = trailer

    def _setup_crypt(self):
        encrypt = self.trailer.get("Encrypt")
        if encrypt is None:
            self._expand_object_streams()
            return
        enc_num = encrypt.num if isinstance(encrypt, Ref) else None
        encrypt = self.resolve(encrypt)
        if not isinstance(encrypt, dict):
            self._expand_object_streams()
            return
        ids = self.resolve(self.trailer.get("ID")) or [b""]
        file_id = ids[0] if isinstance(ids, list) and ids and isinstance(ids[0], bytes) else b""
        from .crypto import Decryptor
        try:
            self.crypt = Decryptor(encrypt, file_id)
        except ValueError as exc:
            raise PDFError("%s is encrypted and %s" % (self.path, exc))
        # Strings in top-level objects are encrypted one by one; objects in
        # object streams are covered by the stream's own encryption.
        for num, (pos, gen, value) in list(self.objects.items()):
            if num == enc_num:
                continue
            if isinstance(value, Stream):
                value.dict = self._decrypt_strings(value.dict, num, gen)
            else:
                self.objects[num] = (pos, gen, self._decrypt_strings(value, num, gen))
        self._expand_object_streams()

    def _decrypt_strings(self, value, num, gen):
        if isinstance(value, bytes):
            return self.crypt.string(num, gen, value)
        if isinstance(value, list):
            return [self._decrypt_strings(v, num, gen) for v in value]
        if isinstance(value, dict):
            return {k: self._decrypt_strings(v, num, gen) for k, v in value.items()}
        return value

    # -- access ----------------------------------------------------------

    def resolve(self, value, depth=0):
        while isinstance(value, Ref) and depth < 32:
            entry = self.objects.get(value.num)
            value = entry[2] if entry else None
            depth += 1
        return value

    def get(self, dic, key, default=None):
        if isinstance(dic, Stream):
            dic = dic.dict
        if not isinstance(dic, dict):
            return default
        value = self.resolve(dic.get(key))
        return default if value is None else value

    def root(self):
        root = self.resolve(self.trailer.get("Root"))
        if isinstance(root, dict) and "Pages" in root:
            return root
        for _pos, _gen, value in self.objects.values():
            if isinstance(value, dict) and value.get("Type") == "Catalog":
                return value
        raise PDFError("%s has no page catalog; the file is damaged" % self.path)

    def pages(self):
        """[(page dict, inherited resources)] in order."""
        out = []
        seen = set()
        inheritable = ("Resources", "MediaBox", "CropBox", "Rotate")

        def walk(node, inherited, depth):
            if depth > 64:
                return
            node_ref = node
            node = self.resolve(node)
            if not isinstance(node, dict):
                return
            key = id(node) if not isinstance(node_ref, Ref) else (node_ref.num, node_ref.gen)
            if key in seen:
                return
            seen.add(key)
            here = dict(inherited)
            for name in inheritable:
                if name in node:
                    here[name] = self.resolve(node[name])
            kids = self.resolve(node.get("Kids"))
            if node.get("Type") == "Pages" or (isinstance(kids, list) and node.get("Type") != "Page"):
                for kid in kids or []:
                    walk(kid, here, depth + 1)
            else:
                out.append((node, here))

        walk(self.root().get("Pages"), {}, 0)
        if not out:
            # No usable tree: fall back to every page object, in file order.
            for _pos, _gen, value in sorted(self.objects.values(), key=lambda v: v[0]):
                if isinstance(value, dict) and value.get("Type") == "Page":
                    out.append((value, {"Resources": self.resolve(value.get("Resources"))}))
        return out

    def info(self):
        info = self.resolve(self.trailer.get("Info"))
        out = {}
        if isinstance(info, dict):
            for key in ("Title", "Author", "Subject", "Creator", "Producer",
                        "CreationDate", "ModDate"):
                value = self.resolve(info.get(key))
                if isinstance(value, bytes):
                    value = text_string(value)
                if value:
                    out[key] = str(value)
        return out

    def font(self, ref_or_dict):
        key = (ref_or_dict.num, ref_or_dict.gen) if isinstance(ref_or_dict, Ref) else id(ref_or_dict)
        font = self._fonts.get(key)
        if font is None:
            font = Font(self, self.resolve(ref_or_dict))
            self._fonts[key] = font
        return font


def text_string(raw):
    """A PDF text string (metadata, bookmarks): UTF-16 with a BOM, UTF-8
    with one (PDF 2.0), or PDFDocEncoding, which is close to Latin-1."""
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", "replace")
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", "replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", "replace")
    return raw.decode("latin-1")


# --- fonts -------------------------------------------------------------------

_ASCII_NAMES = (
    "space exclam quotedbl numbersign dollar percent ampersand quotesingle "
    "parenleft parenright asterisk plus comma hyphen period slash zero one two "
    "three four five six seven eight nine colon semicolon less equal greater "
    "question at A B C D E F G H I J K L M N O P Q R S T U V W X Y Z "
    "bracketleft backslash bracketright asciicircum underscore grave a b c d e "
    "f g h i j k l m n o p q r s t u v w x y z braceleft bar braceright "
    "asciitilde").split()
_LATIN1_NAMES = (
    "nbspace exclamdown cent sterling currency yen brokenbar section dieresis "
    "copyright ordfeminine guillemotleft logicalnot sfthyphen registered macron "
    "degree plusminus twosuperior threesuperior acute mu paragraph "
    "periodcentered cedilla onesuperior ordmasculine guillemotright onequarter "
    "onehalf threequarters questiondown Agrave Aacute Acircumflex Atilde "
    "Adieresis Aring AE Ccedilla Egrave Eacute Ecircumflex Edieresis Igrave "
    "Iacute Icircumflex Idieresis Eth Ntilde Ograve Oacute Ocircumflex Otilde "
    "Odieresis multiply Oslash Ugrave Uacute Ucircumflex Udieresis Yacute Thorn "
    "germandbls agrave aacute acircumflex atilde adieresis aring ae ccedilla "
    "egrave eacute ecircumflex edieresis igrave iacute icircumflex idieresis "
    "eth ntilde ograve oacute ocircumflex otilde odieresis divide oslash ugrave "
    "uacute ucircumflex udieresis yacute thorn ydieresis").split()

GLYPHS = {name: chr(0x20 + i) for i, name in enumerate(_ASCII_NAMES)}
GLYPHS.update({name: chr(0xA0 + i) for i, name in enumerate(_LATIN1_NAMES)})
GLYPHS.update({
    "quoteleft": "‘", "quoteright": "’", "quotedblleft": "“",
    "quotedblright": "”", "quotesinglbase": "‚",
    "quotedblbase": "„", "guilsinglleft": "‹",
    "guilsinglright": "›", "endash": "–", "emdash": "—",
    "bullet": "•", "ellipsis": "…", "dagger": "†",
    "daggerdbl": "‡", "trademark": "™", "perthousand": "‰",
    "minus": "−", "fraction": "⁄", "Euro": "€",
    "florin": "ƒ", "circumflex": "ˆ", "tilde": "˜",
    "Scaron": "Š", "scaron": "š", "OE": "Œ", "oe": "œ",
    "Zcaron": "Ž", "zcaron": "ž", "Ydieresis": "Ÿ",
    "dotlessi": "ı", "Lslash": "Ł", "lslash": "ł",
    "breve": "˘", "dotaccent": "˙", "ring": "˚",
    "ogonek": "˛", "caron": "ˇ", "hungarumlaut": "˝",
    "fi": "fi", "fl": "fl", "ff": "ff", "ffi": "ffi", "ffl": "ffl",
    "middot": "·", "nonbreakingspace": " ", "uni00A0": " ",
    "hyphenminus": "-", "commaaccent": ",", "dotlessj": "ȷ",
})

_STANDARD_HIGH = {
    0x27: "quoteright", 0x60: "quoteleft", 0xA1: "exclamdown", 0xA2: "cent",
    0xA3: "sterling", 0xA4: "fraction", 0xA5: "yen", 0xA6: "florin",
    0xA7: "section", 0xA8: "currency", 0xA9: "quotesingle",
    0xAA: "quotedblleft", 0xAB: "guillemotleft", 0xAC: "guilsinglleft",
    0xAD: "guilsinglright", 0xAE: "fi", 0xAF: "fl", 0xB1: "endash",
    0xB2: "dagger", 0xB3: "daggerdbl", 0xB4: "periodcentered",
    0xB6: "paragraph", 0xB7: "bullet", 0xB8: "quotesinglbase",
    0xB9: "quotedblbase", 0xBA: "quotedblright", 0xBB: "guillemotright",
    0xBC: "ellipsis", 0xBD: "perthousand", 0xBF: "questiondown",
    0xC1: "grave", 0xC2: "acute", 0xC3: "circumflex", 0xC4: "tilde",
    0xC5: "macron", 0xC6: "breve", 0xC7: "dotaccent", 0xC8: "dieresis",
    0xCA: "ring", 0xCB: "cedilla", 0xCD: "hungarumlaut", 0xCE: "ogonek",
    0xCF: "caron", 0xD0: "emdash", 0xE1: "AE", 0xE3: "ordfeminine",
    0xE8: "Lslash", 0xE9: "Oslash", 0xEA: "OE", 0xEB: "ordmasculine",
    0xF1: "ae", 0xF5: "dotlessi", 0xF8: "lslash", 0xF9: "oslash",
    0xFA: "oe", 0xFB: "germandbls",
}


def glyph_to_text(name):
    if name in GLYPHS:
        return GLYPHS[name]
    base = name.split(".", 1)[0]
    if base != name and base in GLYPHS:
        return GLYPHS[base]
    if "_" in base:
        parts = [glyph_to_text(p) for p in base.split("_")]
        if all(parts):
            return "".join(parts)
    m = re.match(r"^uni([0-9A-Fa-f]{4})+$", base)
    if m:
        hexes = re.findall(r"[0-9A-Fa-f]{4}", base[3:])
        try:
            return "".join(chr(int(h, 16)) for h in hexes)
        except ValueError:
            return None
    m = re.match(r"^u([0-9A-Fa-f]{4,6})$", base)
    if m:
        try:
            return chr(int(m.group(1), 16))
        except ValueError:
            return None
    if len(base) == 1:
        return base
    return None


def _base_table(name):
    table = {}
    if name == "MacRomanEncoding":
        for code in range(32, 256):
            table[code] = bytes([code]).decode("mac_roman")
    elif name in ("WinAnsiEncoding", "PDFDocEncoding") or name is None:
        for code in range(32, 256):
            try:
                table[code] = bytes([code]).decode("cp1252")
            except UnicodeDecodeError:
                table[code] = chr(code)
        table[0x7F] = ""
        table[0xAD] = "-"
    else:                                               # StandardEncoding
        for code in range(32, 127):
            table[code] = chr(code)
        for code, glyph in _STANDARD_HIGH.items():
            table[code] = GLYPHS.get(glyph, "")
    return table


# Helvetica advance widths (per 1000 em) for 32..126: the fallback for the
# standard fonts, which PDFs may use without listing any widths.
HELVETICA = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278,
             333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556,
             278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611,
             778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667,
             611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333,
             556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833,
             556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500,
             334, 260, 334, 584]


class CMap:
    """A ToUnicode map: code byte strings to text."""

    def __init__(self, data):
        self.map = {}
        self.ranges = []                 # (length, low bytes, high bytes)
        lex = Lexer(data)
        operands = []
        mode = None
        while True:
            tok = lex.token()
            if tok is None:
                break
            if isinstance(tok, Op) and tok not in ("[", "]"):
                if tok in ("begincodespacerange", "beginbfchar", "beginbfrange",
                           "begincidchar", "begincidrange"):
                    mode = tok[5:]
                    operands = []
                elif tok.startswith("end") and mode:
                    self._apply(mode, operands)
                    mode = None
                    operands = []
                else:
                    operands = []
                continue
            if isinstance(tok, Op) and tok == "[":
                arr = []
                while True:
                    t = lex.token()
                    if t is None or (isinstance(t, Op) and t == "]"):
                        break
                    arr.append(t)
                operands.append(arr)
            else:
                operands.append(tok)

    def _apply(self, mode, ops):
        if mode == "codespacerange":
            for i in range(0, len(ops) - 1, 2):
                lo, hi = ops[i], ops[i + 1]
                if isinstance(lo, bytes) and isinstance(hi, bytes) and len(lo) == len(hi):
                    self.ranges.append((len(lo), lo, hi))
        elif mode == "bfchar":
            for i in range(0, len(ops) - 1, 2):
                src, dst = ops[i], ops[i + 1]
                if isinstance(src, bytes):
                    self.map[src] = _dst_text(dst)
        elif mode == "bfrange":
            for i in range(0, len(ops) - 2, 3):
                lo, hi, dst = ops[i], ops[i + 1], ops[i + 2]
                if not (isinstance(lo, bytes) and isinstance(hi, bytes)):
                    continue
                n = len(lo)
                a, b = int.from_bytes(lo, "big"), int.from_bytes(hi, "big")
                if b - a > 65536:
                    continue
                if isinstance(dst, list):
                    for k, item in enumerate(dst[:b - a + 1]):
                        self.map[(a + k).to_bytes(n, "big")] = _dst_text(item)
                elif isinstance(dst, bytes) and dst:
                    base = int.from_bytes(dst, "big")
                    width = len(dst)
                    for k in range(b - a + 1):
                        value = (base + k).to_bytes(width, "big") if (base + k) < 1 << (8 * width) else dst
                        self.map[(a + k).to_bytes(n, "big")] = _dst_text(value)

    def split(self, data, default_len):
        """Cut a string of codes into individual codes."""
        if not self.ranges:
            n = default_len
            return [data[i:i + n] for i in range(0, len(data), n)]
        codes = []
        i = 0
        while i < len(data):
            for length, lo, hi in sorted(self.ranges):
                chunk = data[i:i + length]
                if len(chunk) == length and all(l <= c <= h for c, l, h in zip(chunk, lo, hi)):
                    codes.append(chunk)
                    i += length
                    break
            else:
                codes.append(data[i:i + 1])
                i += 1
        return codes


def _dst_text(dst):
    if isinstance(dst, bytes):
        try:
            return dst.decode("utf-16-be")
        except UnicodeDecodeError:
            return dst.decode("utf-16-be", "replace")
    if isinstance(dst, Name):
        return glyph_to_text(str(dst)) or ""
    return ""


class Font:
    def __init__(self, doc, fdict):
        self.doc = doc
        fdict = fdict if isinstance(fdict, dict) else {}
        self.subtype = str(fdict.get("Subtype", ""))
        self.base = str(doc.resolve(fdict.get("BaseFont")) or "")
        self.composite = self.subtype == "Type0"
        self.cmap = None
        self.widths = {}
        self.default_width = 1000 if self.composite else 0
        self.scale = 1.0
        self.unknown = 0

        tu = doc.resolve(fdict.get("ToUnicode"))
        if isinstance(tu, Stream):
            try:
                self.cmap = CMap(decode_stream(doc, tu))
            except (PDFError, RecursionError):
                self.cmap = None

        if self.composite:
            descendants = doc.resolve(fdict.get("DescendantFonts")) or []
            desc = doc.resolve(descendants[0]) if descendants else {}
            desc = desc if isinstance(desc, dict) else {}
            self.default_width = doc.resolve(desc.get("DW")) or 1000
            self._cid_widths(doc.resolve(desc.get("W")) or [])
            self.encoding = None
            enc = doc.resolve(fdict.get("Encoding"))
            self.identity = str(enc) in ("Identity-H", "Identity-V")
            ordering = doc.resolve((doc.resolve(desc.get("CIDSystemInfo")) or {}).get("Ordering"))
            self.ordering = ordering.decode("latin-1") if isinstance(ordering, bytes) else str(ordering or "")
        else:
            first = doc.resolve(fdict.get("FirstChar")) or 0
            widths = doc.resolve(fdict.get("Widths")) or []
            for i, w in enumerate(widths if isinstance(widths, list) else []):
                w = doc.resolve(w)
                if isinstance(w, (int, float)):
                    self.widths[first + i] = w
            descriptor = doc.resolve(fdict.get("FontDescriptor"))
            if isinstance(descriptor, dict):
                self.default_width = doc.resolve(descriptor.get("MissingWidth")) or 0
            if self.subtype == "Type3":
                matrix = doc.resolve(fdict.get("FontMatrix")) or [0.001]
                try:
                    self.scale = float(matrix[0]) * 1000
                except (TypeError, ValueError, IndexError):
                    self.scale = 1.0
            self.encoding = self._simple_encoding(fdict, descriptor)
            if not self.widths and not self.default_width:
                if "Courier" in self.base:
                    self.default_width = 600
                else:
                    self.widths = {32 + i: w for i, w in enumerate(HELVETICA)}
                    self.default_width = 500

    def _cid_widths(self, w):
        i = 0
        while i < len(w):
            first = self.doc.resolve(w[i])
            nxt = self.doc.resolve(w[i + 1]) if i + 1 < len(w) else None
            if isinstance(nxt, list):
                for k, width in enumerate(nxt):
                    width = self.doc.resolve(width)
                    if isinstance(width, (int, float)):
                        self.widths[first + k] = width
                i += 2
            else:
                last = nxt
                width = self.doc.resolve(w[i + 2]) if i + 2 < len(w) else None
                if isinstance(first, int) and isinstance(last, int) and isinstance(width, (int, float)):
                    for code in range(first, min(last, first + 65536) + 1):
                        self.widths[code] = width
                i += 3

    def _simple_encoding(self, fdict, descriptor):
        enc = self.doc.resolve(fdict.get("Encoding"))
        base_name = None
        differences = []
        if isinstance(enc, Name):
            base_name = str(enc)
        elif isinstance(enc, dict):
            base = self.doc.resolve(enc.get("BaseEncoding"))
            base_name = str(base) if base else None
            differences = self.doc.resolve(enc.get("Differences")) or []
        if base_name is None:
            symbolic = False
            if isinstance(descriptor, dict):
                flags = self.doc.resolve(descriptor.get("Flags")) or 0
                symbolic = bool(int(flags) & 4) and not bool(int(flags) & 32)
            if self.subtype == "Type1" and not symbolic:
                base_name = "StandardEncoding"
        table = _base_table(base_name)
        code = 0
        for item in differences:
            item = self.doc.resolve(item)
            if isinstance(item, int):
                code = item
            elif isinstance(item, Name):
                text = glyph_to_text(str(item))
                if text is not None:
                    table[code] = text
                code += 1
        return table

    def decode(self, data):
        """[(text, width in text space units of 1/1000, is single-byte space)]"""
        out = []
        if self.composite:
            codes = self.cmap.split(data, 2) if self.cmap else [data[i:i + 2] for i in range(0, len(data), 2)]
        else:
            codes = self.cmap.split(data, 1) if self.cmap and self.cmap.ranges else [data[i:i + 1] for i in range(len(data))]
        for code in codes:
            n = int.from_bytes(code, "big")
            text = None
            if self.cmap is not None:
                text = self.cmap.map.get(code)
            if text is None:
                if self.composite:
                    text = ""
                    self.unknown += 1
                else:
                    text = self.encoding.get(n)
                    if text is None:
                        text = chr(n) if 32 <= n < 127 else ""
            width = self.widths.get(n, self.default_width) * self.scale
            out.append((text, width, len(code) == 1 and n == 32))
        return out


# --- reading a page ----------------------------------------------------------

def _mul(m, n):
    a, b, c, d, e, f = m
    p, q, r, s, t, u = n
    return (a * p + b * r, a * q + b * s, c * p + d * r, c * q + d * s,
            e * p + f * r + t, e * q + f * s + u)


_IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


class _Run:
    __slots__ = ("x0", "x1", "y", "size", "text")

    def __init__(self, x0, x1, y, size, text):
        self.x0, self.x1, self.y, self.size, self.text = x0, x1, y, size, text


class _PageReader:
    def __init__(self, doc):
        self.doc = doc
        self.runs = []
        self.images = 0
        self.budget = 80 * 1024 * 1024

    def run(self, content, resources, ctm=_IDENTITY, depth=0):
        if depth > MAX_DEPTH:
            return
        self.budget -= len(content)
        if self.budget < 0:
            return
        doc = self.doc
        resources = doc.resolve(resources) if resources is not None else {}
        resources = resources if isinstance(resources, dict) else {}
        fonts = doc.resolve(resources.get("Font")) or {}
        xobjects = doc.resolve(resources.get("XObject")) or {}

        lex = Lexer(content)
        stack = []
        gstack = []
        tm = tlm = _IDENTITY
        font = None
        size = 1.0
        tc = tw = rise = 0.0
        th = 1.0
        leading = 0.0

        def show(data):
            nonlocal tm
            if font is None or not isinstance(data, bytes):
                return
            glyphs = font.decode(data)
            advance = 0.0
            text = []
            for ch, width, is_space in glyphs:
                text.append(ch)
                advance += (width / 1000.0 * size + tc + (tw if is_space else 0.0)) * th
            trm = _mul(_mul((size * th, 0, 0, size, 0, rise), tm), ctm)
            start_x, y = trm[4], trm[5]
            eff = (trm[2] ** 2 + trm[3] ** 2) ** 0.5 or abs(size)
            tm = _mul((1, 0, 0, 1, advance, 0), tm)
            end = _mul(_mul((size * th, 0, 0, size, 0, rise), tm), ctm)
            joined = "".join(text)
            if joined:
                x0, x1 = (start_x, end[4]) if end[4] >= start_x else (end[4], start_x)
                self.runs.append(_Run(x0, x1, y, eff, joined))

        while True:
            try:
                tok = lex.token()
            except (IndexError, ValueError):
                break
            if tok is None:
                break
            if not isinstance(tok, Op) or tok in ("[", "<<"):
                if isinstance(tok, Op):
                    try:
                        stack.append(lex._value(tok, False, 0))
                    except PDFError:
                        stack = []
                else:
                    stack.append(tok)
                continue
            op = str(tok)
            try:
                if op == "BT":
                    tm = tlm = _IDENTITY
                elif op == "Tf" and len(stack) >= 2:
                    ref = fonts.get(str(stack[-2])) if isinstance(fonts, dict) else None
                    font = doc.font(ref) if ref is not None else None
                    size = float(stack[-1])
                elif op == "Td" and len(stack) >= 2:
                    tlm = _mul((1, 0, 0, 1, float(stack[-2]), float(stack[-1])), tlm)
                    tm = tlm
                elif op == "TD" and len(stack) >= 2:
                    leading = -float(stack[-1])
                    tlm = _mul((1, 0, 0, 1, float(stack[-2]), float(stack[-1])), tlm)
                    tm = tlm
                elif op == "Tm" and len(stack) >= 6:
                    tlm = tm = tuple(float(v) for v in stack[-6:])
                elif op == "T*":
                    tlm = _mul((1, 0, 0, 1, 0, -leading), tlm)
                    tm = tlm
                elif op == "Tj" and stack:
                    show(stack[-1])
                elif op == "'" and stack:
                    tlm = _mul((1, 0, 0, 1, 0, -leading), tlm)
                    tm = tlm
                    show(stack[-1])
                elif op == '"' and len(stack) >= 3:
                    tw, tc = float(stack[-3]), float(stack[-2])
                    tlm = _mul((1, 0, 0, 1, 0, -leading), tlm)
                    tm = tlm
                    show(stack[-1])
                elif op == "TJ" and stack and isinstance(stack[-1], list):
                    for item in stack[-1]:
                        if isinstance(item, bytes):
                            show(item)
                        elif isinstance(item, (int, float)):
                            tm = _mul((1, 0, 0, 1, -float(item) / 1000.0 * size * th, 0), tm)
                elif op == "Tc" and stack:
                    tc = float(stack[-1])
                elif op == "Tw" and stack:
                    tw = float(stack[-1])
                elif op == "Tz" and stack:
                    th = float(stack[-1]) / 100.0
                elif op == "TL" and stack:
                    leading = float(stack[-1])
                elif op == "Ts" and stack:
                    rise = float(stack[-1])
                elif op == "q":
                    gstack.append(ctm)
                elif op == "Q":
                    if gstack:
                        ctm = gstack.pop()
                elif op == "cm" and len(stack) >= 6:
                    ctm = _mul(tuple(float(v) for v in stack[-6:]), ctm)
                elif op == "Do" and stack and isinstance(xobjects, dict):
                    self._xobject(xobjects.get(str(stack[-1])), resources, ctm, depth)
                elif op == "BI":
                    self._skip_inline_image(lex)
                    self.images += 1
            except (TypeError, ValueError, ZeroDivisionError):
                pass
            stack = []

    def _xobject(self, ref, resources, ctm, depth):
        xobj = self.doc.resolve(ref)
        if not isinstance(xobj, Stream):
            return
        subtype = xobj.get("Subtype")
        if subtype == "Image":
            self.images += 1
            return
        if subtype != "Form":
            return
        matrix = self.doc.resolve(xobj.get("Matrix")) or list(_IDENTITY)
        try:
            matrix = tuple(float(self.doc.resolve(v)) for v in matrix[:6])
        except (TypeError, ValueError):
            matrix = _IDENTITY
        inner = self.doc.resolve(xobj.get("Resources")) or resources
        self.run(decode_stream(self.doc, xobj), inner, _mul(matrix, ctm), depth + 1)

    @staticmethod
    def _skip_inline_image(lex):
        data = lex.data
        idx = data.find(b"ID", lex.pos)
        if idx < 0:
            lex.pos = len(data)
            return
        m = re.compile(rb"[\x00\t\n\x0c\r ]EI(?=[\x00\t\n\x0c\r ]|$)").search(data, idx + 3)
        lex.pos = m.end() if m else len(data)


def _layout(runs):
    """Runs of glyphs to lines of text, top of the page first."""
    if not runs:
        return ""
    runs = [r for r in runs if r.text]
    runs.sort(key=lambda r: (-round(r.y, 1), r.x0))
    lines = []
    for run in runs:
        placed = False
        if lines:
            line = lines[-1]
            tolerance = max(min(run.size, line["size"]) * 0.5, 1.0)
            if abs(line["y"] - run.y) <= tolerance:
                line["runs"].append(run)
                line["size"] = max(line["size"], run.size)
                placed = True
        if not placed:
            lines.append({"y": run.y, "size": run.size, "runs": [run]})

    out = []
    prev_y = prev_size = None
    for line in lines:
        parts = []
        last = None
        for run in sorted(line["runs"], key=lambda r: r.x0):
            if last is not None:
                # Bold faked by painting the same text twice, offset a hair.
                # The margin has to be a hair: "ll" painted one glyph per run
                # is the same text a narrow letter-width apart, and a wider
                # margin turned "skill" into "skil".
                if (run.text == last.text and run.x0 < last.x1
                        and abs(run.x0 - last.x0) < max(run.size * 0.06, 0.3)):
                    continue
                gap = run.x0 - last.x1
                size = max(run.size, 1.0)
                if gap > size * 2.5:
                    parts.append("   ")
                elif gap > size * 0.12 and not parts[-1].endswith(" ") and not run.text.startswith(" "):
                    parts.append(" ")
            parts.append(run.text)
            last = run
        text = "".join(parts).rstrip()
        if not text.strip():
            continue
        if prev_y is not None and prev_y - line["y"] > max(prev_size, line["size"]) * 1.9:
            out.append("")
        out.append(text)
        prev_y, prev_size = line["y"], line["size"]
    return "\n".join(out)


_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi",
              "ﬄ": "ffl", " ": " ", "­": ""}


def _clean(text):
    for k, v in _LIGATURES.items():
        text = text.replace(k, v)
    return "".join(ch for ch in text if ch in "\n\t" or ch >= " ")


def page_texts(doc, pages=None):
    """[(page number, text, note)] for the requested pages."""
    out = []
    all_pages = doc.pages()
    for number, (page, inherited) in enumerate(all_pages, 1):
        if pages and number not in pages:
            continue
        reader = _PageReader(doc)
        contents = doc.resolve(page.get("Contents"))
        streams = contents if isinstance(contents, list) else [contents]
        chunks = []
        for s in streams:
            s = doc.resolve(s)
            if isinstance(s, Stream):
                chunks.append(decode_stream(doc, s))
        resources = inherited.get("Resources") or doc.resolve(page.get("Resources"))
        if chunks:
            reader.run(b"\n".join(chunks), resources)
        text = _clean(_layout(reader.runs))
        note = ""
        if not text.strip() and reader.images:
            note = "this page is an image (scanned?); there is no text layer to read"
        unknown = sum(f.unknown for f in doc._fonts.values())
        if unknown and not text.strip():
            note = note or "its fonts carry no map from glyphs to characters"
        out.append((number, text, note))
    return out, len(all_pages)


def read(path, pages=None):
    doc = Document(path)
    texts, total = page_texts(doc, pages)
    if not texts:
        return "(no pages in that range; the PDF has %d)" % total
    out = []
    for number, text, note in texts:
        body = text if text.strip() else "(no text%s)" % (": " + note if note else "")
        out.append("--- page %d of %d ---\n%s" % (number, total, body))
    return "\n\n".join(out)


def info(path):
    doc = Document(path)
    meta = doc.info()
    meta["Pages"] = str(len(doc.pages()))
    if doc.crypt is not None:
        meta["Encrypted"] = "yes (opened without a password)"
    return meta
