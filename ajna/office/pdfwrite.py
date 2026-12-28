"""Write a PDF: text, tables and headings on pages, with no library.

Two layers live here. `Canvas` knows PDF: fonts, pages, lines, links,
bookmarks. `report()` knows documents: it takes markdown and lays it out with
one fixed design, so the same words always give the same pages and no model
is involved in how they look. The invoice design is in invoice.py.

Fonts. The fourteen fonts every PDF reader has cover Western European text
and nothing else; they have no rupee sign. For any other character a font on
this machine that contains it is found, and only the shapes used are put in
the file. Scripts whose letters change shape next to each other (Hindi,
Arabic, Thai...) need a shaping engine this module does not have, and would
come out wrong, so they are refused by name with .docx as the way out.
"""

import os
import re
import struct
import sys
import time
import zlib

from . import OfficeError
from .docx import _BULLET, _HEADING, _NUMBERED, _TABLE_ROW, _TABLE_SEP, _split_row

PAGE = (595.28, 841.89)                 # A4
MARGIN = 56
INK, MUTE, LINE, SOFT, ACCENT = "1B2333", "667085", "D5D9E2", "F4F5F8", "1F3A6E"
PRODUCER = "Ajna"

# Advance widths of Helvetica and Helvetica-Bold for bytes 32-255 of cp1252.
_REGULAR = [int(w) for w in """
    278 278 355 556 556 889 667 191 333 333 389 584 278 333 278 278 556 556 556 556 556 556 556 556 556 556 278
    278 584 584 584 556 1015 667 667 722 722 667 611 778 722 278 500 667 556 833 722 778 667 778 722 667 611 722
    667 944 667 667 611 278 278 278 469 556 333 556 556 500 556 556 278 556 556 222 222 500 222 833 556 556 556
    556 333 500 278 556 500 722 500 500 500 334 260 334 584 750 556 350 222 556 333 1000 556 556 333 1000 667
    333 1000 350 611 350 350 222 222 333 333 350 556 1000 333 1000 500 333 944 350 500 667 278 333 556 556 556
    556 260 556 333 737 370 556 584 333 737 552 400 549 333 333 333 576 537 333 333 333 365 556 834 834 834 611
    667 667 667 667 667 667 1000 722 667 667 667 667 278 278 278 278 722 722 778 778 778 778 778 584 778 722 722
    722 722 667 667 611 556 556 556 556 556 556 889 500 556 556 556 556 278 278 278 278 556 556 556 556 556 556
    556 549 611 556 556 556 556 500 556 500""".split()]
_BOLD = [int(w) for w in """
    278 333 474 556 556 889 722 238 333 333 389 584 278 333 278 278 556 556 556 556 556 556 556 556 556 556 333
    333 584 584 584 611 975 722 722 722 722 667 611 778 722 278 556 722 611 833 722 778 667 778 722 667 611 722
    667 944 667 667 611 333 278 333 584 556 333 556 611 556 611 556 333 611 611 278 278 556 278 889 611 611 611
    611 389 556 333 611 556 778 556 556 500 389 280 389 584 750 556 350 278 556 500 1000 556 556 333 1000 667
    333 1000 350 611 350 350 278 278 500 500 350 556 1000 333 1000 556 333 944 350 500 667 278 333 556 556 556
    556 280 556 333 737 370 556 584 333 737 552 400 549 333 333 333 576 556 333 333 333 365 556 834 834 834 611
    722 722 722 722 722 722 1000 722 667 667 667 667 278 278 278 278 722 722 778 778 778 778 778 584 778 722 722
    722 722 667 667 611 556 556 556 556 556 556 889 556 556 556 556 556 278 278 278 278 611 611 611 611 611 611
    611 549 611 611 611 611 611 556 611 556""".split()]

_SHAPED = ((0x0590, 0x08ff, "Arabic or Hebrew"), (0x0900, 0x0dff, "Hindi or another Indian script"),
           (0x0e00, 0x0fff, "Thai, Lao or Tibetan"), (0x1000, 0x109f, "Burmese"), (0x1780, 0x17ff, "Khmer"))
_INVISIBLE = dict.fromkeys([0xad, 0x200b, 0x200c, 0x200d, 0x2060, 0xfe0e, 0xfe0f, 0xfeff])


def _num(value):
    return ("%.2f" % value).rstrip("0").rstrip(".")


# --- fonts --------------------------------------------------------------------

class TrueType:
    """The parts of a .ttf/.ttc needed to measure, and embed, some characters."""

    def __init__(self, path):
        self.fh = open(path, "rb")
        base = 0
        head = self.fh.read(16)
        if head[:4] == b"ttcf":
            base = struct.unpack(">I", head[12:16])[0]
        self.fh.seek(base + 4)
        count = struct.unpack(">H", self.fh.read(2))[0]
        self.fh.seek(base + 12)
        raw = self.fh.read(16 * count)
        self.tables = {}
        for i in range(count):
            tag, _sum, offset, size = struct.unpack(">4sIII", raw[16 * i:16 * i + 16])
            self.tables[tag.decode("latin-1")] = (offset, size)
        if "glyf" not in self.tables:
            raise ValueError("no TrueType outlines")
        self.head, self.hhea, self.maxp = self.table("head"), self.table("hhea"), self.table("maxp")
        self.units = struct.unpack(">H", self.head[18:20])[0]
        self.metrics = struct.unpack(">H", self.hhea[34:36])[0]
        self.hmtx = self.table("hmtx")
        rights = struct.unpack(">H", self.table("OS/2")[8:10])[0] if "OS/2" in self.tables else 0
        self.allowed = rights & 0x000f != 2         # 2 = the maker forbids embedding
        self.cmap = self._read_cmap()
        self.loca = None
        self.used = {0: 0}                          # glyph in the font -> glyph in our subset
        self.chars = {}                             # glyph in our subset -> character

    def table(self, tag):
        offset, size = self.tables[tag]
        self.fh.seek(offset)
        return self.fh.read(size)

    def _read_cmap(self):
        data = self.table("cmap")
        subs = {}
        for i in range(struct.unpack(">H", data[2:4])[0]):
            platform, encoding, offset = struct.unpack(">HHI", data[4 + 8 * i:12 + 8 * i])
            subs[(platform, encoding)] = offset
        out = {}
        for key in ((3, 10), (0, 6), (0, 4), (3, 1), (0, 3)):
            if key not in subs:
                continue
            at = subs[key]
            form = struct.unpack(">H", data[at:at + 2])[0]
            if form == 12:
                for i in range(struct.unpack(">I", data[at + 12:at + 16])[0]):
                    first, last, glyph = struct.unpack(">III", data[at + 16 + 12 * i:at + 28 + 12 * i])
                    for code in range(first, min(last, first + 70000) + 1):
                        out[code] = glyph + code - first
                return out
            if form == 4:
                n = struct.unpack(">H", data[at + 6:at + 8])[0] // 2
                row = lambda skip, t: struct.unpack(">%d%s" % (n, t), data[at + skip:at + skip + 2 * n])
                ends, starts = row(14, "H"), row(16 + 2 * n, "H")
                deltas, offsets = row(16 + 4 * n, "h"), row(16 + 6 * n, "H")
                for i in range(n):
                    for code in range(starts[i], min(ends[i], 0xfffe) + 1):
                        glyph = code
                        if offsets[i]:
                            p = at + 16 + 6 * n + 2 * i + offsets[i] + 2 * (code - starts[i])
                            glyph = struct.unpack(">H", data[p:p + 2])[0]
                            if not glyph:
                                continue
                        out[code] = (glyph + deltas[i]) & 0xffff
                return out
        return out

    def advance(self, glyph):
        at = 4 * min(glyph, self.metrics - 1)
        return struct.unpack(">H", self.hmtx[at:at + 2])[0] * 1000.0 / self.units

    def use(self, char):
        glyph = self.cmap[ord(char)]
        if glyph not in self.used:
            self.used[glyph] = len(self.used)
        self.chars[self.used[glyph]] = char
        return self.used[glyph]

    def _outline(self, glyph):
        if self.loca is None:
            raw = self.table("loca")
            long = struct.unpack(">h", self.head[50:52])[0]
            self.loca = struct.unpack(">%d%s" % (len(raw) // (4 if long else 2), "I" if long else "H"),
                                      raw[:len(raw) // 4 * 4 if long else len(raw) // 2 * 2])
            if not long:
                self.loca = [2 * v for v in self.loca]
        start, end = self.loca[glyph], self.loca[glyph + 1]
        self.fh.seek(self.tables["glyf"][0] + start)
        return bytearray(self.fh.read(end - start))

    def subset(self):
        """A font file with only the glyphs used, renumbered from 0."""
        outlines, done = {}, 0
        order = list(self.used)
        while done < len(order):                    # composite glyphs pull in their parts
            old = order[done]
            data = self._outline(old)
            if len(data) > 10 and struct.unpack(">h", data[:2])[0] < 0:
                at, flags = 10, 0x20
                while flags & 0x20:
                    flags, part = struct.unpack(">HH", data[at:at + 4])
                    if part not in self.used:
                        self.used[part] = len(self.used)
                        order.append(part)
                    data[at + 2:at + 4] = struct.pack(">H", self.used[part])
                    at += 4 + (4 if flags & 1 else 2)
                    at += 2 if flags & 8 else 4 if flags & 0x40 else 8 if flags & 0x80 else 0
            outlines[self.used[old]] = data
            done += 1
        count = len(self.used)
        glyf, loca, hmtx = bytearray(), [0], bytearray()
        for new in range(count):
            glyf += outlines[new] + b"\0" * (-len(outlines[new]) % 4)
            loca.append(len(glyf))
        for old, _new in sorted(self.used.items(), key=lambda kv: kv[1]):
            if old < self.metrics:
                hmtx += self.hmtx[4 * old:4 * old + 4]
            else:
                bearing = 4 * self.metrics + 2 * (old - self.metrics)
                hmtx += self.hmtx[4 * self.metrics - 4:4 * self.metrics - 2] + self.hmtx[bearing:bearing + 2]
        tables = {"head": self.head[:50] + struct.pack(">h", 1) + self.head[52:],
                  "hhea": self.hhea[:34] + struct.pack(">H", count),
                  "maxp": self.maxp[:4] + struct.pack(">H", count) + self.maxp[6:],
                  "hmtx": bytes(hmtx), "loca": struct.pack(">%dI" % len(loca), *loca), "glyf": bytes(glyf)}
        for tag in ("cvt ", "fpgm", "prep"):
            if tag in self.tables:
                tables[tag] = self.table(tag)
        power = 1
        while power * 2 <= len(tables):
            power *= 2
        out = bytearray(struct.pack(">IHHHH", 0x10000, len(tables), power * 16,
                                    power.bit_length() - 1, len(tables) * 16 - power * 16))
        body, start = bytearray(), 12 + 16 * len(tables)
        for tag in sorted(tables):
            data = tables[tag] + b"\0" * (-len(tables[tag]) % 4)
            total = sum(struct.unpack(">%dI" % (len(data) // 4), data)) & 0xffffffff
            out += struct.pack(">4sIII", tag.encode(), total, start + len(body), len(tables[tag]))
            body += data
        return bytes(out + body)


_SYSTEM = (("arial.ttf", "arialbd.ttf"), ("Arial.ttf", "Arial Bold.ttf"),
           ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf"), ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
           ("NotoSans-Regular.ttf", "NotoSans-Bold.ttf"), ("segoeui.ttf", "segoeuib.ttf"),
           ("seguisym.ttf",) * 2, ("Arial Unicode.ttf",) * 2, ("msyh.ttc", "msyhbd.ttc"),
           ("YuGothR.ttc", "YuGothB.ttc"), ("malgun.ttf", "malgunbd.ttf"), ("wqy-microhei.ttc",) * 2)
_FOUND = None


def _font_files():
    global _FOUND
    if _FOUND is None:
        if sys.platform == "win32":
            dirs = [os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts")]
        elif sys.platform == "darwin":
            dirs = ["/System/Library/Fonts", "/Library/Fonts"]
        else:
            dirs = ["/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.local/share/fonts"),
                    os.path.expanduser("~/.fonts")]
        _FOUND = {}
        for top in dirs:
            for base, _dirs, names in os.walk(top):
                for name in names:
                    _FOUND.setdefault(name, os.path.join(base, name))
    return _FOUND


_BASE = {"": "Helvetica", "b": "Helvetica-Bold", "i": "Helvetica-Oblique",
         "bi": "Helvetica-BoldOblique", "c": "Courier"}


class Fonts:
    def __init__(self):
        self.where = {}             # (char, bold) -> base14 | (file, TrueType) | None
        self.loaded = {}
        self.names = {}             # font key -> resource name, in order of use
        self.missing = {}

    def _font(self, name):
        if name not in self.loaded:
            path, font = _font_files().get(name), None
            if path:
                try:
                    font = TrueType(path)
                    font = font if font.allowed else None
                except (OSError, ValueError, KeyError, struct.error, IndexError):
                    font = None
            self.loaded[name] = font
        return self.loaded[name]

    def find(self, char, bold):
        key = (char, bold)
        if key not in self.where:
            answer = None
            try:
                char.encode("cp1252")
                answer = "base"
            except UnicodeEncodeError:
                code = ord(char)
                for low, high, script in _SHAPED:
                    if low <= code <= high:
                        raise OfficeError(
                            "this text contains %s (%r), which needs letter shaping the PDF writer does not "
                            "have; it would come out wrong. Write a .docx instead: Word shapes it "
                            "correctly and can save it as PDF" % (script, char))
                for pair in _SYSTEM:
                    font = self._font(pair[1 if bold else 0]) or self._font(pair[0])
                    if font and font.cmap.get(code):
                        answer = font
                        break
            self.where[key] = answer
        return self.where[key]

    def runs(self, text, style):
        """[(font key, text)] with each character in a font that has it."""
        out, bold = [], "b" in style
        for char in text:
            font = self.find(char, bold)
            if font is None:
                self.missing[char] = self.missing.get(char, 0) + 1
                continue
            key = style if font == "base" else font
            if out and out[-1][0] is key or out and out[-1][0] == key:
                out[-1][1].append(char)
            else:
                out.append((key, [char]))
        return [(key, "".join(chars)) for key, chars in out]

    def width(self, text, style, size):
        total, bold = 0.0, "b" in style
        for char in text:
            font = self.find(char, bold)
            if font == "base":
                total += 600 if style == "c" else (_BOLD if bold else _REGULAR)[char.encode("cp1252")[0] - 32]
            elif font is not None:
                total += font.advance(font.cmap[ord(char)])
        return total * size / 1000.0


# --- the page -----------------------------------------------------------------

def clean(text):
    """What can be drawn on one line: no control or invisible characters."""
    text = text.translate(_INVISIBLE).replace("\t", "    ")
    return "".join(" " if c.isspace() else c for c in text if c.isspace() or (c.isprintable()))


class Canvas:
    def __init__(self, title="", author=""):
        self.title, self.author = title, author
        self.fonts = Fonts()
        self.pages = []             # [(drawing operations, links)]
        self.marks = []             # [(level, text, page, y)]
        self.new_page()

    def new_page(self):
        self.pages.append(([], []))
        self.y = MARGIN             # measured down from the top edge

    @property
    def bottom(self):
        return PAGE[1] - MARGIN - 14

    def text(self, x, y, text, style="", size=10, color=INK, page=None):
        """Draw one line with its baseline at `y`. Returns the width."""
        ops = self.pages[-1 if page is None else page][0]
        start = x
        for key, chunk in self.fonts.runs(text, style):
            name = self.fonts.names.setdefault(key, "F%d" % (len(self.fonts.names) + 1))
            if isinstance(key, str):
                raw = chunk.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
                shown = b"(" + raw + b")"
            else:
                shown = b"<" + b"".join(b"%04X" % key.use(c) for c in chunk) + b">"
            ops.append(b"BT %s rg /%s %s Tf %s %s Td %s Tj ET" % (
                _rgb(color), name.encode(), _num(size).encode(), _num(x).encode(),
                _num(PAGE[1] - y).encode(), shown))
            x += self.fonts.width(chunk, style, size)
        return x - start

    def right(self, x, y, text, style="", size=10, color=INK):
        self.text(x - self.fonts.width(text, style, size), y, text, style, size, color)

    def box(self, x, y, w, h, color):
        self.pages[-1][0].append(b"%s rg %s re f" % (_rgb(color), " ".join(
            _num(v) for v in (x, PAGE[1] - y - h, w, h)).encode()))

    def rule(self, x, y, w, color=LINE, thick=0.6):
        self.box(x, y, w, thick, color)

    def link(self, x, y, w, h, url):
        self.pages[-1][1].append((x, PAGE[1] - y - h, x + w, PAGE[1] - y, url))

    def wrap(self, spans, size, width):
        """Break [(text, style, url)] into lines of the same."""
        lines, line, used = [], [], 0.0
        for text, style, url in spans:
            for word in re.findall(r"\s+|[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]|[^\s\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+", text):
                if word.isspace():
                    word = " "
                w = self.fonts.width(word, style, size)
                if used + w > width and word != " " and line:
                    lines.append(line)
                    line, used = [], 0.0
                while w > width and len(word) > 1:              # a word longer than the line
                    n, room = 0, width
                    while n < len(word) and room >= 0:
                        room -= self.fonts.width(word[n], style, size)
                        n += 1
                    n = max(1, n - (room < 0))
                    lines.append([(word[:n], style, url)])
                    word = word[n:]
                    w = self.fonts.width(word, style, size)
                if word == " " and not line:
                    continue
                if line and line[-1][1:] == (style, url):
                    line[-1] = (line[-1][0] + word, style, url)
                else:
                    line.append((word, style, url))
                used += w
        if line:
            lines.append(line)
        for each in lines:
            each[-1] = (each[-1][0].rstrip(), each[-1][1], each[-1][2])
        return lines or [[("", "", None)]]

    def spans(self, x, y, line, size, color=INK):
        for text, style, url in line:
            w = self.text(x, y, text, style, size, ACCENT if url else color)
            if url:
                self.link(x, y - size * 0.8, w, size * 1.1, url)
                self.rule(x, y + 1.5, w, ACCENT, 0.4)
            x += w

    def measure(self, line, size):
        return sum(self.fonts.width(t, s, size) for t, s, _u in line)

    def save(self, path):
        objects = [b"", b""]                                    # 1 catalog, 2 page tree

        def add(body):
            objects.append(body)
            return len(objects)

        def stream(data, extra=b""):
            data = zlib.compress(data, 9)
            return add(b"<< %s/Filter /FlateDecode /Length %d >>\nstream\n%s\nendstream" % (extra, len(data), data))

        resources = b""
        for key, name in self.fonts.names.items():
            if isinstance(key, str):
                number = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /%s /Encoding /WinAnsiEncoding >>"
                             % _BASE[key].encode())
            else:
                number = self._embed(key, name, add, stream)
            resources += b"/%s %d 0 R " % (name.encode(), number)
        kids = []
        for ops, links in self.pages:
            content = stream(b"\n".join(ops))
            notes = b" ".join(
                b"<< /Type /Annot /Subtype /Link /Border [0 0 0] /Rect [%s] /A << /S /URI /URI %s >> >>"
                % (" ".join(_num(v) for v in link[:4]).encode(),
                   _literal(re.sub(r"[^\x21-\x7e]", lambda m: "".join("%%%02X" % b for b in m.group().encode()), link[4])))
                for link in links)
            kids.append(add(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %s %s] /Contents %d 0 R "
                            b"/Resources << /Font << %s>> >>%s >>" % (
                                _num(PAGE[0]).encode(), _num(PAGE[1]).encode(), content, resources,
                                b" /Annots [%s]" % notes if notes else b"")))
        outline = self._outline(kids, objects, add)
        objects[0] = b"<< /Type /Catalog /Pages 2 0 R%s >>" % outline
        objects[1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (
            len(kids), b" ".join(b"%d 0 R" % k for k in kids))
        info = add(b"<< /Title %s /Author %s /Producer %s /CreationDate (D:%s) >>" % (
            _literal(self.title), _literal(self.author), _literal(PRODUCER),
            time.strftime("%Y%m%d%H%M%S").encode()))
        out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for number, body in enumerate(objects, 1):
            offsets.append(len(out))
            out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
        table = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
        out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
        out += b"trailer\n<< /Size %d /Root 1 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
            len(objects) + 1, info, table)
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(out)
        os.replace(tmp, path)
        return len(out)

    def _outline(self, kids, objects, add):
        if len(self.marks) < 2:
            return b""
        root = add(b"")
        numbers = [add(b"") for _ in self.marks]
        parents, stack = [], []
        for i, (level, *_rest) in enumerate(self.marks):
            while stack and self.marks[stack[-1]][0] >= level:
                stack.pop()
            parents.append(stack[-1] if stack else None)
            stack.append(i)
        family = {}
        for i, parent in enumerate(parents):
            family.setdefault(parent, []).append(i)

        def ends(i):
            own = family.get(i)
            return b" /First %d 0 R /Last %d 0 R /Count %d" % (
                numbers[own[0]], numbers[own[-1]], len(own)) if own else b""
        for i, (_level, text, page, y) in enumerate(self.marks):
            near = family[parents[i]]
            at = near.index(i)
            objects[numbers[i] - 1] = b"<< /Title %s /Parent %d 0 R /Dest [%d 0 R /XYZ 0 %s 0]%s%s%s >>" % (
                _literal(text), root if parents[i] is None else numbers[parents[i]], kids[page],
                _num(PAGE[1] - y).encode(), b" /Prev %d 0 R" % numbers[near[at - 1]] if at else b"",
                b" /Next %d 0 R" % numbers[near[at + 1]] if at + 1 < len(near) else b"", ends(i))
        objects[root - 1] = b"<< /Type /Outlines%s >>" % ends(None)
        return b" /Outlines %d 0 R" % root

    @staticmethod
    def _embed(font, name, add, stream):
        data = font.subset()
        label = b"/AJNA%s+Embedded" % bytes([64 + int(name[1:]) // 26 % 26 + 1, 65 + int(name[1:]) % 26])
        file = stream(data, b"/Length1 %d " % len(data))
        box = [v * 1000 // font.units for v in struct.unpack(">4h", font.head[36:44])]
        up, down = (v * 1000 // font.units for v in struct.unpack(">2h", font.hhea[4:8]))
        about = add(b"<< /Type /FontDescriptor /FontName %s /Flags 4 /FontBBox [%d %d %d %d] /ItalicAngle 0 "
                    b"/Ascent %d /Descent %d /CapHeight %d /StemV 80 /FontFile2 %d 0 R >>"
                    % ((label,) + tuple(box) + (up, down, up, file)))
        widths = b" ".join(b"%d [%s]" % (new, _num(font.advance(old)).encode())
                           for old, new in font.used.items())
        child = add(b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont %s /CIDSystemInfo << /Registry (Adobe) "
                    b"/Ordering (Identity) /Supplement 0 >> /FontDescriptor %d 0 R /CIDToGIDMap /Identity "
                    b"/DW 1000 /W [%s] >>" % (label, about, widths))
        pairs = [b"<%04X> <%s>" % (g, c.encode("utf-16-be").hex().upper().encode()) for g, c in font.chars.items()]
        chunks = b"\n".join(b"%d beginbfchar\n%s\nendbfchar" % (len(pairs[i:i + 100]), b"\n".join(pairs[i:i + 100]))
                            for i in range(0, len(pairs), 100))
        unicode_map = stream(b"/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n/CMapName /X def\n"
                             b"/CMapType 2 def\n1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
                             + chunks + b"\nendcmap\nend\nend")
        return add(b"<< /Type /Font /Subtype /Type0 /BaseFont %s /Encoding /Identity-H "
                   b"/DescendantFonts [%d 0 R] /ToUnicode %d 0 R >>" % (label, child, unicode_map))


def _rgb(color):
    return b" ".join(_num(int(color[i:i + 2], 16) / 255.0).encode() for i in (0, 2, 4))


def _literal(text):
    try:
        raw = str(text).encode("ascii")
    except UnicodeEncodeError:
        return b"<" + ("\ufeff" + str(text)).encode("utf-16-be", "replace").hex().encode() + b">"
    return b"(" + re.sub(rb"([\\()])", rb"\\\1", raw) + b")"


# --- markdown -----------------------------------------------------------------

_INLINE = re.compile(r"\\([\\`*_{}\[\]()#+.!|-])|`([^`]+)`|\*\*\*(.+?)\*\*\*|\*\*(.+?)\*\*|__(.+?)__|"
                     r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])|(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)|"
                     r"!?\[([^\]]*)\]\(([^)\s]+)[^)]*\)|<(https?://[^>\s]+)>")


def inline(text, style="", url=None):
    """Markdown inside one paragraph as [(text, style, url)]."""
    out, at = [], 0
    mix = lambda extra: "".join(c for c in "bi" if c in style + extra)
    for m in _INLINE.finditer(text):
        if m.start() > at:
            out.append((text[at:m.start()], style, url))
        at = m.end()
        escaped, code, both, bold, bold2, italic, italic2, label, target, bare = m.groups()
        if escaped:
            out.append((escaped, style, url))
        elif code:
            out.append((code, "c", url))
        elif both:
            out += inline(both, mix("bi"), url)
        elif bold or bold2:
            out += inline(bold or bold2, mix("b"), url)
        elif italic or italic2:
            out += inline(italic or italic2, mix("i"), url)
        else:
            target = target or bare
            safe = re.match(r"(https?://|mailto:)", target, re.I)
            out += inline(label, style, target if safe else url) if label else [(target, style, target if safe else url)]
    if at < len(text):
        out.append((text[at:], style, url))
    return [(clean(t), s, u) for t, s, u in out if clean(t)]


def blocks(text):
    """Markdown as a list of (kind, ...) blocks."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, para, i = [], [], 0

    def flush():
        if para:
            out.append(("p", " ".join(s.strip() for s in para)))
            del para[:]
    while i < len(lines):
        line, stripped = lines[i], lines[i].strip()
        i += 1
        if stripped.startswith("```"):
            flush()
            code = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1
            out.append(("code", code))
        elif not stripped:
            flush()
        elif _HEADING.match(stripped):
            flush()
            m = _HEADING.match(stripped)
            out.append(("h", len(m.group(1)), m.group(2)))
        elif _TABLE_ROW.match(line):
            flush()
            rows, i = [], i - 1
            while i < len(lines) and _TABLE_ROW.match(lines[i]):
                if not _TABLE_SEP.match(lines[i]):
                    rows.append(_split_row(lines[i]))
                i += 1
            if rows:
                out.append(("table", rows))
        elif re.match(r"^(-{3,}|\*{3,}|_{3,})$", stripped):
            flush()
            out.append(("hr",))
        elif stripped.startswith(">"):
            flush()
            quote = [stripped.lstrip("> ")]
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip().lstrip("> "))
                i += 1
            out.append(("quote", " ".join(quote)))
        elif _BULLET.match(line) or _NUMBERED.match(line):
            flush()
            m = _BULLET.match(line)
            marker = "\u2022" if m else re.match(r"\s*(\d+)", line).group(1) + "."
            m = m or _NUMBERED.match(line)
            words = [m.group(2)]
            while i < len(lines) and lines[i].startswith((" ", "\t")) and lines[i].strip() \
                    and not _BULLET.match(lines[i]) and not _NUMBERED.match(lines[i]):
                words.append(lines[i].strip())
                i += 1
            out.append(("li", len(m.group(1).expandtabs(4)) // 2, marker, " ".join(words)))
        else:
            para.append(line)
    flush()
    return out


# --- the table ----------------------------------------------------------------

_NUMBER = re.compile(r"^[^\w\d]{0,3}[-+(]?[\d.,]+\)?\s*[%\w]{0,3}$")


def table(page, rows, x, width, size=9, pad=5, align=None, first=False):
    """A table whose header repeats on every page it runs over.

    `align` says which columns are set to the right (otherwise those that hold
    numbers), and `first` gives all spare width to the first column."""
    count = max(len(r) for r in rows)
    cells = [[inline(c) for c in list(r) + [""] * (count - len(r))] for r in rows]
    cells[0] = [[(t, "b" if s != "c" else s, u) for t, s, u in c] for c in cells[0]]
    plain = [["".join(t for t, _s, _u in c).strip() for c in r] for r in cells]
    right = [len(rows) > 1 and sum(bool(_NUMBER.match(r[c])) for r in plain[1:] if r[c]) * 10
             >= 7 * max(1, sum(bool(r[c]) for r in plain[1:])) for c in range(count)]
    right = align or right
    while True:
        want, least = [], []
        for c in range(count):
            want.append(max(page.measure(r[c], size) for r in cells) + 2 * pad + 1)
            least.append(min(want[c], 2 * pad + 1 + max(
                [page.fonts.width(w, s, size) for r in cells for t, s, _u in r[c] for w in t.split()] or [0])))
        if sum(least) <= width or size <= 6.5:
            break
        size -= 0.5
    if sum(want) <= width:
        spare = (width - sum(want)) / count
        widths = [w + spare for w in want]
        if first:
            widths = [want[0] + spare * count] + want[1:]
    elif first and width - sum(want[1:]) >= max(least[0], width * 0.3):
        widths = [width - sum(want[1:])] + want[1:]
    elif sum(least) <= width:
        room = (width - sum(least)) / max(1e-6, sum(w - m for w, m in zip(want, least)))
        widths = [m + (w - m) * room for w, m in zip(want, least)]
    else:
        widths = [m * width / sum(least) for m in least]
    step = size * 1.35

    def draw(index, lines, first=0, most=None):
        tall = max(len(c) for c in lines)
        shown = min(tall - first, most or tall)
        height = shown * step + 2 * pad
        if index == 0 and not bare:
            page.box(x, page.y, width, height, SOFT)
        left = x
        for c, cell in enumerate(lines):
            for n, line in enumerate(cell[first:first + shown]):
                at = left + pad
                if right[c]:
                    at = left + widths[c] - pad - page.measure(line, size)
                page.spans(at, page.y + pad + n * step + size * 0.95, line, size)
            left += widths[c]
        page.y += height
        page.rule(x, page.y, width, ACCENT if index == 0 and not bare else LINE)
        return shown

    laid = [[page.wrap(c, size, widths[i] - 2 * pad) for i, c in enumerate(r)] for r in cells]
    header = max(len(c) for c in laid[0]) * step + 2 * pad
    repeat = header < (page.bottom - MARGIN) / 3
    bare = len(rows) > 1 and not any(plain[0])          # markdown needs a header row even when it is empty
    if bare:
        laid, repeat = laid[1:], False
        page.rule(x, page.y, width)
    if page.y + header + 2 * step > page.bottom:
        page.new_page()
    for index, lines in enumerate(laid):
        tall, done = max(len(c) for c in lines), 0
        while done < tall:
            room = int((page.bottom - page.y - 2 * pad) / step)
            if room < min(tall - done, 6) or room < 1:
                page.new_page()
                if index and repeat:
                    draw(0, laid[0])
                room = max(1, int((page.bottom - page.y - 2 * pad) / step))
            done += draw(index, lines, done, room)


# --- the report design --------------------------------------------------------

def report(path, text, title=None, author="", date=""):
    """Lay markdown out as a report. Returns {"pages", "bytes", "missing"}."""
    items = blocks(text)
    if not title and items and items[0][0] == "h" and items[0][1] == 1:
        title = "".join(t for t, _s, _u in inline(items.pop(0)[2]))
    page = Canvas(title or os.path.splitext(os.path.basename(path))[0], author)
    x, width = MARGIN, PAGE[0] - 2 * MARGIN

    def need(height):
        if page.y + height > page.bottom:
            page.new_page()

    def flow(spans, size, left=0, lead=1.45, color=INK, before=None):
        for n, line in enumerate(page.wrap(spans, size, width - left)):
            need(size * lead)
            if n == 0 and before:
                before()
            page.spans(x + left, page.y + size, line, size, color)
            page.y += size * lead

    if title:
        page.box(x, page.y, 36, 4, ACCENT)
        page.y += 16
        flow([(clean(title), "b", None)], 23, lead=1.2)
        byline = " \u00b7 ".join(clean(s) for s in (author, date) if s)
        if byline:
            page.y += 3
            flow([(byline, "", None)], 10, color=MUTE)
        page.y += 16
    sizes = {1: 17, 2: 14, 3: 12, 4: 11, 5: 10.5, 6: 10.5}
    for n, item in enumerate(items):
        kind = item[0]
        if kind == "h":
            size = sizes[item[1]]
            spans = [(t, "b" if s != "c" else s, u) for t, s, u in inline(item[2])]
            if n:
                page.y += size * 0.8
            need(size * 1.3 + 44)                   # never a heading alone at the foot of a page
            page.marks.append((item[1], "".join(t for t, _s, _u in spans), len(page.pages) - 1, page.y))
            flow(spans, size, lead=1.3, color=ACCENT if item[1] < 3 else INK)
            page.y += 4
        elif kind == "p":
            flow(inline(item[1]), 10.5)
            page.y += 7
        elif kind == "li":
            left = 14 + 16 * min(item[1], 5)
            mark = item[2]
            flow(inline(item[3]), 10.5, left + (4 if len(mark) > 2 else 0), before=lambda: page.text(
                x + left - 12 - (4 if len(mark) > 2 else 0), page.y + 10.5, mark, "", 10.5, MUTE))
            page.y += 7 if n + 1 == len(items) or items[n + 1][0] != "li" else 2
        elif kind == "quote":
            lines = page.wrap(inline(item[1], "i"), 10.5, width - 16)
            for line in lines:
                need(16)
                page.box(x, page.y, 2.5, 15.5, LINE)
                page.spans(x + 14, page.y + 10.5, line, 10.5, MUTE)
                page.y += 15.3
            page.y += 8
        elif kind == "code":
            page.y += 2
            room = int((width - 16) / (0.6 * 8.5))
            for source in item[1] or [""]:
                source = clean(source)
                for at in range(0, max(1, len(source)), room):
                    need(12)
                    page.box(x, page.y, width, 12.2, SOFT)
                    page.text(x + 8, page.y + 8.8, source[at:at + room], "c", 8.5)
                    page.y += 12
            page.y += 10
        elif kind == "table":
            page.y += 2
            table(page, item[1], x, width)
            page.y += 12
        elif kind == "hr":
            need(14)
            page.rule(x, page.y + 5, width)
            page.y += 14
    footer(page, page.title)
    size = page.save(path)
    return {"pages": len(page.pages), "bytes": size, "missing": dict(page.fonts.missing)}


def footer(page, label):
    total = len(page.pages)
    label = clean(label)
    for n in range(total):
        y = PAGE[1] - MARGIN + 14
        number = "Page %d of %d" % (n + 1, total)
        page.text(PAGE[0] - MARGIN - page.fonts.width(number, "", 8), y, number, "", 8, MUTE, page=n)
        while label and page.fonts.width(label, "", 8) > 360:
            label = label[:-5].rstrip() + "..." if len(label) > 8 else ""
        page.text(MARGIN, y, label, "", 8, MUTE, page=n)


# --- the check ----------------------------------------------------------------

def missing_words(path, text):
    """Words of `text` that cannot be read back out of the finished PDF."""
    wanted = []
    for item in blocks(text):
        parts = [c for r in item[1] for c in r] if item[0] == "table" else [item[-1]] if item[0] != "hr" else []
        for part in parts:
            spans = [(clean(s), "", None) for s in part] if item[0] == "code" else inline(part)
            wanted.append((" " if item[0] == "code" else "").join(t for t, _s, _u in spans))
    return missing_text(path, wanted)


def missing_text(path, strings):
    from . import pdf
    back = " ".join(t for _n, t, _note in pdf.page_texts(pdf.Document(path))[0])
    have, solid = set(re.findall(r"\w+", back)), "".join(back.split())
    wanted = [w for s in strings for w in re.findall(r"\w+", s)]
    return [w for w in dict.fromkeys(wanted) if w not in have and w not in solid and len(w) < 25]
