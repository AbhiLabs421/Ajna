"""OpenDocument text and presentations (.odt, .odp), as LibreOffice and
Google Docs export them. Spreadsheets (.ods) live in `sheets`."""

from .package import Archive, attr, local

_CONTAINERS = {"section", "list", "list-item", "list-header", "index-body",
               "table-of-content", "illustration-index", "text-box", "frame",
               "custom-shape", "g", "notes", "table-header-rows",
               "table-rows", "table-row-group"}


def _inline(element):
    out = [element.text or ""]
    for e in element:
        name = local(e.tag)
        if name == "s":
            try:
                out.append(" " * int(attr(e, "c", "1")))
            except ValueError:
                out.append(" ")
        elif name == "tab":
            out.append("\t")
        elif name == "line-break":
            out.append("\n")
        elif name in ("note", "annotation"):
            pass
        else:
            out.append(_inline(e))
        out.append(e.tail or "")
    return "".join(out)


def _blocks(element, depth=0, out=None):
    out = [] if out is None else out
    for e in element:
        name = local(e.tag)
        if name == "h":
            try:
                level = int(attr(e, "outline-level", "1"))
            except ValueError:
                level = 1
            text = _inline(e).strip()
            if text:
                out.append("#" * min(max(level, 1), 6) + " " + text)
        elif name == "p":
            text = _inline(e).strip()
            if text:
                out.append(text)
        elif name == "list":
            for item in e:
                if local(item.tag) not in ("list-item", "list-header"):
                    continue
                inner = _blocks(item, depth + 1, [])
                for i, line in enumerate(inner):
                    if i == 0:
                        out.append("  " * depth + "- " + line)
                    elif line.lstrip().startswith("- "):
                        out.append(line)          # a nested list, already indented
                    else:
                        out.append("  " * (depth + 1) + line)
        elif name == "table":
            rows = []
            for row in e.iter():
                if local(row.tag) != "table-row":
                    continue
                cells = []
                for cell in row:
                    if local(cell.tag) == "table-cell":
                        cells.append(" / ".join(_blocks(cell, 0, [])).replace("|", "\\|"))
                rows.append(cells)
            if rows:
                width = max(len(r) for r in rows)
                for i, row in enumerate(rows):
                    out.append("| " + " | ".join(row + [""] * (width - len(row))) + " |")
                    if i == 0:
                        out.append("|" + "---|" * width)
        elif name == "page":
            out.append("--- slide %d ---" % (sum(1 for x in out if x.startswith("--- slide")) + 1))
            _blocks(e, depth, out)
        elif name in _CONTAINERS or name in ("text", "presentation", "body"):
            _blocks(e, depth, out)
    return out


def read_text(path):
    with Archive(path) as archive:
        content = archive.xml("content.xml")
        body = next((e for e in content if local(e.tag) == "body"), content)
        lines = _blocks(body)
    return "\n".join(lines).strip() or "(document has no text)"
