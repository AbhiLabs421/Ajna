"""PowerPoint (.pptx): the text of every slide, in presentation order, with
speaker notes.

Slide order is the order in presentation.xml, not the file names: a deck
whose slides were rearranged keeps `slide1.xml` for what is now slide 7.
Within a slide, shapes are read top-to-bottom then left-to-right by their
position, which is the order a person reads them in; the order they sit in
the XML is the order they were drawn.
"""

from .package import Archive, attr, child, children, local, rel_id



def _shape_position(shape):
    for e in shape.iter():
        if local(e.tag) == "off":
            try:
                return int(attr(e, "y", "0")), int(attr(e, "x", "0"))
            except ValueError:
                break
    return (10 ** 12, 10 ** 12)


def _paragraphs(body):
    """Text of each <a:p> under `body`, keeping bullets' indent levels."""
    lines = []
    for p in body.iter():
        if local(p.tag) != "p":
            continue
        parts = []
        for e in p:
            name = local(e.tag)
            if name in ("r", "fld"):
                t = child(e, "t")
                parts.append(t.text or "" if t is not None else "")
            elif name == "br":
                parts.append("\n")
        text = "".join(parts).strip()
        if not text:
            continue
        ppr = child(p, "pPr")
        try:
            level = int(attr(ppr, "lvl", "0")) if ppr is not None else 0
        except ValueError:
            level = 0
        lines.append("  " * level + text)
    return lines


def _table(graphic):
    rows = []
    for tr in graphic.iter():
        if local(tr.tag) != "tr":
            continue
        cells = []
        for tc in children(tr, "tc"):
            cells.append(" ".join(_paragraphs(tc)).replace("|", "\\|"))
        rows.append(cells)
    if not rows:
        return []
    width = max(len(r) for r in rows)
    out = []
    for i, row in enumerate(rows):
        out.append("| " + " | ".join(row + [""] * (width - len(row))) + " |")
        if i == 0:
            out.append("|" + "---|" * width)
    return out


def _shapes(tree):
    """Every text-bearing shape, flattening groups, in reading order."""
    found = []

    def walk(container):
        for shape in container:
            name = local(shape.tag)
            if name == "grpSp":
                walk(shape)
            elif name == "sp":
                body = child(shape, "txBody")
                if body is not None:
                    lines = _paragraphs(body)
                    if lines:
                        found.append((_shape_position(shape), _is_title(shape), lines))
            elif name == "graphicFrame":
                lines = _table(shape)
                if lines:
                    found.append((_shape_position(shape), False, lines))

    spTree = next((e for e in tree.iter() if local(e.tag) == "spTree"), None)
    if spTree is not None:
        walk(spTree)
    found.sort(key=lambda item: (not item[1], item[0]))
    return found


def _is_title(shape):
    for e in shape.iter():
        if local(e.tag) == "ph":
            return attr(e, "type") in ("title", "ctrTitle")
    return False


def read(path, pages=None):
    archive = Archive(path)
    try:
        main = "ppt/presentation.xml"
        for rtype, target in archive.rels("_rels/.rels").values():
            if rtype == "officeDocument":
                main = target
        pres = archive.xml(main)
        rels = archive.rels(main)
        order = []
        lst = child(pres, "sldIdLst")
        for sld in (children(lst, "sldId") if lst is not None else []):
            rid = rel_id(sld)
            if rid in rels and rels[rid][0] == "slide":
                order.append(rels[rid][1])

        out = []
        for number, part in enumerate(order, 1):
            if pages and number not in pages:
                continue
            tree = archive.xml(part)
            show = attr(tree, "show", "1")
            heading = "--- slide %d%s ---" % (number, " (hidden)" if show == "0" else "")
            body = []
            for _pos, is_title, lines in _shapes(tree):
                if is_title:
                    body.append("# " + " ".join(lines))
                else:
                    body.extend(lines)
            notes_part = next((t for k, t in archive.rels(part).values()
                               if k == "notesSlide"), None)
            if notes_part and archive.has(notes_part):
                notes = []
                for _pos, _t, lines in _shapes(archive.xml(notes_part)):
                    # The notes page repeats the slide number in a placeholder.
                    if len(lines) == 1 and lines[0].strip().isdigit():
                        continue
                    notes.extend(lines)
                if notes:
                    body.append("Notes: " + "\n".join(notes))
            out.append(heading + "\n" + ("\n".join(body) if body else "(no text)"))
        if not order:
            return "(presentation has no slides)"
        if not out:
            return "(no slides in that range; the deck has %d)" % len(order)
        return "\n\n".join(out)
    finally:
        archive.close()


def slide_count(path):
    with Archive(path) as archive:
        main = "ppt/presentation.xml"
        for rtype, target in archive.rels("_rels/.rels").values():
            if rtype == "officeDocument":
                main = target
        lst = child(archive.xml(main), "sldIdLst")
        return len(children(lst, "sldId")) if lst is not None else 0
