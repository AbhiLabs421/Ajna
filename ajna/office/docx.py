"""Word documents (.docx): read to markdown-ish text, write from it.

Reading keeps what changes meaning -- headings, list items and their
numbering, tables, line and tab breaks -- and drops what only changes looks.
Tracked deletions are left out and tracked insertions kept, so the text is
the document as it would read with every change accepted.

Writing takes the same markdown subset back: `#` headings, `-` and `1.`
lists, `|` tables, `**bold**`, `*italic*`, `` `code` ``, fenced code blocks
and `>` quotes. The result opens in Word, LibreOffice and Google Docs with
real heading styles, so a table of contents and the navigation pane work.
"""

import re

from .package import (Archive, attr, child, children, escape, local,
                      write_zip)

# --- reading -----------------------------------------------------------------

_SKIP = {"del", "moveFrom", "rPr", "pPr", "commentRangeStart",
         "commentRangeEnd", "proofErr", "bookmarkStart", "bookmarkEnd",
         "instrText", "delText", "fldChar", "lastRenderedPageBreak"}
_BULLET_FORMATS = {"bullet", "none", ""}
_LIST_ITEM = re.compile(r"^\s*(-|\d+\.|[a-zA-Z]\.)\s")


class _Reader:
    def __init__(self, path):
        self.archive = Archive(path)
        main = "word/document.xml"
        for rtype, target in self.archive.rels("_rels/.rels").values():
            if rtype == "officeDocument":
                main = target
        self.main = main
        self.doc = self.archive.xml(main)
        rels = self.archive.rels(main)
        self.style_names = self._styles(rels)
        self.numbering = self._numbering(rels)
        self.counters = {}

    def _styles(self, rels):
        part = next((t for k, t in rels.values() if k == "styles"), None)
        names = {}
        self.style_numbering = {}
        tree = self.archive.maybe_xml(part) if part else None
        if tree is None:
            return names
        based = {}
        for style in children(tree, "style"):
            sid = attr(style, "styleId")
            name = attr(child(style, "name"), "val", sid or "")
            outline = None
            ppr = child(style, "pPr")
            if ppr is not None and child(ppr, "outlineLvl") is not None:
                try:
                    outline = int(attr(child(ppr, "outlineLvl"), "val"))
                except (TypeError, ValueError):
                    outline = None
            # "List Bullet" and "List Number" carry their numbering in the
            # style, not in the paragraph.
            numpr = child(ppr, "numPr") if ppr is not None else None
            if numpr is not None:
                self.style_numbering[sid] = (attr(child(numpr, "numId"), "val"),
                                             attr(child(numpr, "ilvl"), "val", "0"))
            parent = attr(child(style, "basedOn"), "val")
            if parent:
                based[sid] = parent
            names[sid] = (name.lower(), outline)
        for sid in list(names):
            seen, cur = set(), sid
            while (sid not in self.style_numbering and cur in based
                   and cur not in seen):
                seen.add(cur)
                cur = based[cur]
                if cur in self.style_numbering:
                    self.style_numbering[sid] = self.style_numbering[cur]
        return names

    def _numbering(self, rels):
        part = next((t for k, t in rels.values() if k == "numbering"), None)
        tree = self.archive.maybe_xml(part) if part else None
        formats = {}
        if tree is None:
            return formats
        abstract = {}
        for an in children(tree, "abstractNum"):
            levels = {}
            for lvl in children(an, "lvl"):
                try:
                    ilvl = int(attr(lvl, "ilvl", "0"))
                except ValueError:
                    continue
                levels[ilvl] = attr(child(lvl, "numFmt"), "val", "bullet")
            abstract[attr(an, "abstractNumId")] = levels
        for num in children(tree, "num"):
            ref = attr(child(num, "abstractNumId"), "val")
            formats[attr(num, "numId")] = abstract.get(ref, {})
        return formats

    # -- blocks ----------------------------------------------------------

    def blocks(self, container):
        out = []
        for el in container:
            name = local(el.tag)
            if name == "p":
                line = self.paragraph(el)
                if line is not None:
                    out.append(line)
            elif name == "tbl":
                out.append(self.table(el))
            elif name in ("sdt", "customXml", "ins", "smartTag"):
                content = child(el, "sdtContent") if name == "sdt" else el
                if content is not None:
                    out.extend(self.blocks(content))
        return out

    def paragraph(self, p):
        text = self.inline(p).strip("\n")
        ppr = child(p, "pPr")
        style_id = attr(child(ppr, "pStyle"), "val") if ppr is not None else None
        style_name, outline = self.style_names.get(style_id, ((style_id or "").lower(), None))
        if ppr is not None and child(ppr, "outlineLvl") is not None:
            try:
                outline = int(attr(child(ppr, "outlineLvl"), "val"))
            except (TypeError, ValueError):
                pass

        level = None
        if style_name == "title":
            level = 1
        else:
            m = re.match(r"^heading\s*(\d)$", style_name)
            if m:
                level = int(m.group(1))
            elif outline is not None and outline < 9:
                level = outline + 1
        if level and text.strip():
            self.counters.clear()
            return "#" * min(level, 6) + " " + text.strip()

        numpr = child(ppr, "numPr") if ppr is not None else None
        num_id, ilvl_text = self.style_numbering.get(style_id, (None, "0"))
        if numpr is not None:
            num_id = attr(child(numpr, "numId"), "val", num_id)
            ilvl_text = attr(child(numpr, "ilvl"), "val", ilvl_text)
        if num_id and text.strip():
            if num_id != "0":
                try:
                    ilvl = int(ilvl_text or "0")
                except ValueError:
                    ilvl = 0
                fmt = self.numbering.get(num_id, {}).get(ilvl, "bullet")
                key = (num_id, ilvl)
                # A deeper item resets nothing above it; a shallower one
                # restarts everything below.
                for k in [k for k in self.counters if k[0] == num_id and k[1] > ilvl]:
                    del self.counters[k]
                self.counters[key] = self.counters.get(key, 0) + 1
                if fmt in _BULLET_FORMATS:
                    marker = "-"
                elif fmt in ("lowerLetter", "upperLetter"):
                    n = self.counters[key]
                    letter = chr(96 + (n - 1) % 26 + 1)
                    marker = (letter if fmt == "lowerLetter" else letter.upper()) + "."
                else:
                    marker = "%d." % self.counters[key]
                return "  " * ilvl + marker + " " + text.strip()
        return text

    def inline(self, element):
        parts = []
        for el in element:
            name = local(el.tag)
            if name in _SKIP:
                continue
            if name == "t":
                parts.append(el.text or "")
            elif name == "tab":
                parts.append("\t")
            elif name in ("br", "cr"):
                parts.append("\n")
            elif name == "noBreakHyphen":
                parts.append("-")
            elif name == "sym":
                code = attr(el, "char")
                try:
                    parts.append(chr(int(code, 16)) if code else "")
                except ValueError:
                    pass
            elif name in ("drawing", "pict", "object"):
                # Text boxes keep their own paragraphs inside.
                boxes = [e for e in el.iter() if local(e.tag) == "txbxContent"]
                for box in boxes:
                    inner = " ".join(b for b in self.blocks(box) if b.strip())
                    if inner:
                        parts.append(" [" + inner + "] ")
            elif name == "footnoteReference":
                parts.append("[^%s]" % attr(el, "id", "?"))
            else:
                parts.append(self.inline(el))
        return "".join(parts)

    def table(self, tbl):
        rows = []
        for tr in children(tbl, "tr"):
            cells = []
            for tc in children(tr, "tc"):
                inner = [b for b in self.blocks(tc) if b.strip()]
                text = " / ".join(b.replace("\n", " ").strip() for b in inner)
                cells.append(text.replace("|", "\\|"))
            rows.append(cells)
        if not rows:
            return ""
        width = max(len(r) for r in rows)
        lines = []
        for i, row in enumerate(rows):
            row = row + [""] * (width - len(row))
            lines.append("| " + " | ".join(row) + " |")
            if i == 0:
                lines.append("|" + "---|" * width)
        return "\n".join(lines)

    def footnotes(self):
        rels = self.archive.rels(self.main)
        part = next((t for k, t in rels.values() if k == "footnotes"), None)
        tree = self.archive.maybe_xml(part) if part else None
        if tree is None:
            return []
        notes = []
        for fn in children(tree, "footnote"):
            if attr(fn, "type") in ("separator", "continuationSeparator"):
                continue
            text = " ".join(b.strip() for b in self.blocks(fn) if b.strip())
            if text:
                notes.append("[^%s]: %s" % (attr(fn, "id"), text))
        return notes


def read(path):
    reader = _Reader(path)
    try:
        body = child(reader.doc, "body")
        blocks = reader.blocks(body) if body is not None else []
        out = []
        for block in blocks:
            # Collapse runs of empty paragraphs (spacing done with Enter).
            if not block.strip() and out and not out[-1].strip():
                continue
            out.append(block)
        notes = reader.footnotes()
        if notes:
            out += ["---"] + notes
        text = ""
        prev_item = False
        for block in out:
            if not block.strip():
                continue
            item = bool(_LIST_ITEM.match(block))
            # List items sit on consecutive lines, as they would in markdown.
            text += ("\n" if item and prev_item else "\n\n") + block
            prev_item = item
        return text.strip() or "(document has no text)"
    finally:
        reader.archive.close()


# --- writing -----------------------------------------------------------------

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def _runs(text, base_bold=False):
    """`**bold**`, `*italic*` / `_italic_` and `` `code` `` to Word runs."""
    out = []
    pattern = re.compile(r"(\*\*.+?\*\*|__.+?__|`[^`]+`|\*[^*\s][^*]*?\*|(?<![\w])_[^_\s][^_]*?_(?![\w]))")
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            out.append(_run(text[pos:m.start()], bold=base_bold))
        token = m.group(0)
        if token.startswith("**") or token.startswith("__"):
            out.append(_run(token[2:-2], bold=True))
        elif token.startswith("`"):
            out.append(_run(token[1:-1], bold=base_bold, code=True))
        else:
            out.append(_run(token[1:-1], bold=base_bold, italic=True))
        pos = m.end()
    if pos < len(text):
        out.append(_run(text[pos:], bold=base_bold))
    return "".join(out)


def _run(text, bold=False, italic=False, code=False):
    props = ""
    if bold or italic or code:
        props = "<w:rPr>%s%s%s</w:rPr>" % (
            '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/>' if code else "",
            "<w:b/>" if bold else "", "<w:i/>" if italic else "")
    pieces = []
    for i, line in enumerate(text.split("\n")):
        if i:
            pieces.append("<w:br/>")
        segs = line.split("\t")
        for j, seg in enumerate(segs):
            if j:
                pieces.append("<w:tab/>")
            if seg:
                pieces.append('<w:t xml:space="preserve">%s</w:t>' % escape(seg))
    return "<w:r>%s%s</w:r>" % (props, "".join(pieces))


def _para(text, style=None, num=None, ilvl=0, bold=False):
    ppr = ""
    inner = ""
    if style:
        inner += '<w:pStyle w:val="%s"/>' % style
    if num is not None:
        inner += '<w:numPr><w:ilvl w:val="%d"/><w:numId w:val="%d"/></w:numPr>' % (ilvl, num)
    if inner:
        ppr = "<w:pPr>%s</w:pPr>" % inner
    return "<w:p>%s%s</w:p>" % (ppr, _runs(text, base_bold=bold) if text else "")


def _table(rows):
    width = max(len(r) for r in rows)
    col = 9000 // max(width, 1)
    out = ['<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="0" w:type="auto"/>'
           '<w:tblLook w:val="04A0" w:firstRow="1" w:lastRow="0" w:firstColumn="1" '
           'w:lastColumn="0" w:noHBand="0" w:noVBand="1"/></w:tblPr><w:tblGrid>']
    out.append('<w:gridCol w:w="%d"/>' % col * width)
    out.append("</w:tblGrid>")
    for i, row in enumerate(rows):
        row = list(row) + [""] * (width - len(row))
        out.append("<w:tr>")
        if i == 0:
            out[-1] = '<w:tr><w:trPr><w:tblHeader/></w:trPr>'
        for cell in row:
            out.append('<w:tc><w:tcPr><w:tcW w:w="%d" w:type="dxa"/></w:tcPr>%s</w:tc>'
                       % (col, _para(str(cell), bold=(i == 0))))
        out.append("</w:tr>")
    out.append("</w:tbl>")
    # Word merges two adjacent tables, and a table must not end the body
    # right before sectPr in some readers; an empty paragraph after keeps both apart.
    out.append("<w:p/>")
    return "".join(out)


_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^(\s*)\d+[.)]\s+(.*)$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def _split_row(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    cells = re.split(r"(?<!\\)\|", line)
    return [c.strip().replace("\\|", "|") for c in cells]


def markdown_to_body(text):
    """Returns (body xml, list instances) for the markdown subset."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body = []
    lists = []            # one entry per list instance: "bullet" | "decimal"
    current = None        # (kind, num id) of the list being written
    paragraph = []
    i = 0

    def flush():
        if paragraph:
            body.append(_para(" ".join(s.strip() for s in paragraph)))
            paragraph[:] = []

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("```"):
            flush()
            current = None
            i += 1
            code = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1
            for code_line in code or [""]:
                body.append('<w:p><w:pPr><w:pStyle w:val="Code"/></w:pPr>%s</w:p>'
                            % (_run(code_line) if code_line else ""))
            continue

        if not stripped:
            flush()
            current = None
            i += 1
            continue

        m = _HEADING.match(stripped)
        if m:
            flush()
            current = None
            body.append(_para(m.group(2), style="Heading%d" % len(m.group(1))))
            i += 1
            continue

        if _TABLE_ROW.match(line):
            flush()
            current = None
            rows = []
            while i < len(lines) and _TABLE_ROW.match(lines[i]):
                if not _TABLE_SEP.match(lines[i]):
                    rows.append(_split_row(lines[i]))
                i += 1
            if rows:
                body.append(_table(rows))
            continue

        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", stripped):
            flush()
            current = None
            body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
                        if stripped.startswith("_") else
                        '<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" '
                        'w:space="1" w:color="auto"/></w:pBdr></w:pPr></w:p>')
            i += 1
            continue

        mb = _BULLET.match(line)
        mn = _NUMBERED.match(line)
        if mb or mn:
            flush()
            m = mb or mn
            kind = "bullet" if mb else "decimal"
            ilvl = min(len(m.group(1).replace("\t", "  ")) // 2, 8)
            if current is None or (ilvl == 0 and current[0] != kind):
                lists.append(kind)
                current = (kind, len(lists))
            body.append(_para(m.group(2), style="ListParagraph",
                              num=current[1], ilvl=ilvl))
            i += 1
            continue

        if stripped.startswith(">"):
            flush()
            current = None
            body.append(_para(stripped.lstrip(">").strip(), style="Quote"))
            i += 1
            continue

        current = None
        paragraph.append(line)
        i += 1
    flush()
    return "".join(body), lists


def write(path, text, title=None):
    """Write `text` (markdown subset) as a .docx. Returns a short summary."""
    body, lists = markdown_to_body(text)
    if title:
        body = _para(title, style="Title") + body
    sect = ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
            'w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>')
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<w:document %s %s><w:body>%s%s</w:body></w:document>'
                % (_W, _R, body, sect))
    parts = {
        "[Content_Types].xml": _CONTENT_TYPES,
        "_rels/.rels": _ROOT_RELS,
        "word/document.xml": document,
        "word/_rels/document.xml.rels": _DOC_RELS,
        "word/styles.xml": _STYLES,
        "word/numbering.xml": _numbering_xml(lists),
    }
    write_zip(path, parts)
    return {"paragraphs": body.count("<w:p>") + body.count("<w:p/>"),
            "tables": body.count("<w:tbl>"), "lists": len(lists)}


def _numbering_xml(lists):
    bullets = ["•", "◦", "▪"]
    abstract = []
    for aid, kind in enumerate(("bullet", "decimal")):
        levels = []
        for ilvl in range(9):
            indent = 720 * (ilvl + 1)
            if kind == "bullet":
                fmt, text = "bullet", bullets[ilvl % 3]
                font = '<w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/></w:rPr>'
            else:
                fmt = ("decimal", "lowerLetter", "lowerRoman")[ilvl % 3]
                text, font = "%%%d." % (ilvl + 1), ""
            levels.append(
                '<w:lvl w:ilvl="%d"><w:start w:val="1"/><w:numFmt w:val="%s"/>'
                '<w:lvlText w:val="%s"/><w:lvlJc w:val="left"/>'
                '<w:pPr><w:ind w:left="%d" w:hanging="360"/></w:pPr>%s</w:lvl>'
                % (ilvl, fmt, text, indent, font))
        abstract.append('<w:abstractNum w:abstractNumId="%d"><w:multiLevelType '
                        'w:val="hybridMultilevel"/>%s</w:abstractNum>'
                        % (aid, "".join(levels)))
    nums = []
    for num_id, kind in enumerate(lists, 1):
        aid = 0 if kind == "bullet" else 1
        # Each numbered list restarts at 1 rather than continuing the last.
        override = ('<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride>'
                    if kind == "decimal" else "")
        nums.append('<w:num w:numId="%d"><w:abstractNumId w:val="%d"/>%s</w:num>'
                    % (num_id, aid, override))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<w:numbering %s>%s%s</w:numbering>' % (_W, "".join(abstract), "".join(nums)))


_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
    'officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-'
    'officedocument.wordprocessingml.styles+xml"/>'
    '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-'
    'officedocument.wordprocessingml.numbering+xml"/>'
    '</Types>')

_ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/officeDocument" Target="word/document.xml"/></Relationships>')

_DOC_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/styles" Target="styles.xml"/>'
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/numbering" Target="numbering.xml"/></Relationships>')


def _heading_style(level, size, color="2F5496"):
    return ('<w:style w:type="paragraph" w:styleId="Heading%d"><w:name w:val="heading %d"/>'
            '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:uiPriority w:val="9"/>'
            '<w:qFormat/><w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="%d" '
            'w:after="80"/><w:outlineLvl w:val="%d"/></w:pPr><w:rPr><w:b/>'
            '<w:color w:val="%s"/><w:sz w:val="%d"/><w:szCs w:val="%d"/></w:rPr></w:style>'
            % (level, level, 360 if level == 1 else 240, level - 1, color, size, size))


_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<w:styles ' + _W + '>'
    '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" '
    'w:eastAsia="Calibri" w:cs="Calibri"/><w:sz w:val="22"/><w:szCs w:val="22"/>'
    '<w:lang w:val="en-US"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
    '<w:spacing w:after="160" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
    '</w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
    '<w:qFormat/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/>'
    '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr>'
    '<w:spacing w:after="240"/></w:pPr><w:rPr><w:sz w:val="52"/><w:szCs w:val="52"/>'
    '</w:rPr></w:style>'
    + _heading_style(1, 32) + _heading_style(2, 26) + _heading_style(3, 24)
    + _heading_style(4, 22) + _heading_style(5, 22, "1F3763") + _heading_style(6, 22, "1F3763") +
    '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
    '<w:basedOn w:val="Normal"/><w:uiPriority w:val="34"/><w:qFormat/><w:pPr>'
    '<w:spacing w:after="60"/><w:contextualSpacing/></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/>'
    '<w:basedOn w:val="Normal"/><w:qFormat/><w:pPr><w:ind w:left="720" w:right="720"/>'
    '</w:pPr><w:rPr><w:i/><w:color w:val="404040"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Code"><w:name w:val="Code"/>'
    '<w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="0" w:line="240" '
    'w:lineRule="auto"/><w:shd w:val="clear" w:color="auto" w:fill="F2F2F2"/></w:pPr>'
    '<w:rPr><w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/>'
    '<w:sz w:val="20"/></w:rPr></w:style>'
    '<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/>'
    '<w:tblPr><w:tblInd w:w="0" w:type="dxa"/><w:tblCellMar><w:top w:w="0" w:type="dxa"/>'
    '<w:left w:w="108" w:type="dxa"/><w:bottom w:w="0" w:type="dxa"/>'
    '<w:right w:w="108" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>'
    '<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/>'
    '<w:basedOn w:val="TableNormal"/><w:pPr><w:spacing w:after="0" w:line="240" '
    'w:lineRule="auto"/></w:pPr><w:tblPr><w:tblBorders>'
    '<w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '</w:tblBorders></w:tblPr></w:style>'
    '</w:styles>')
