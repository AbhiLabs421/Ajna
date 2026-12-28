"""The `sheet` and `doc` tools: spreadsheets and documents, read and written.

`read` already turns any of these files into text. These two exist for what
plain text cannot do: name a sheet and a range, search a workbook, see the
formulas behind the numbers, pick pages out of a long PDF, and make a real
.xlsx or .docx rather than a text file with the wrong extension.
"""

import json
import os

from . import Result, register
from .. import office, ui
from .. import lazy

sheetlib = lazy.module("ajna.office.sheets")


def _target(ctx, path):
    target = ctx.resolve(path)
    if os.path.isdir(target):
        raise office.OfficeError("%s is a directory" % ctx.rel(target))
    return target


def _rows_arg(rows):
    """Rows as the model sends them: a list of lists, a JSON string of one,
    a list of objects (keys become the header), or CSV-ish text."""
    if isinstance(rows, str):
        text = rows.strip()
        try:
            rows = json.loads(text)
        except ValueError:
            import csv
            import io
            rows = list(csv.reader(io.StringIO(text)))
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise office.OfficeError("rows must be a list of rows, each a list of cells")
    if rows and all(isinstance(r, dict) for r in rows):
        header = []
        for r in rows:
            for key in r:
                if key not in header:
                    header.append(key)
        return [header] + [[r.get(k) for k in header] for r in rows]
    return [r if isinstance(r, list) else [r] for r in rows]


def _confirm_write(ctx, target, preview):
    if ctx.permit("write", ctx.rel(target), preview):
        return True
    return False


def _prepare(ctx, target):
    parent = os.path.dirname(target)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    if ctx.checkpoint:
        ctx.checkpoint.record(target, "write")


# --- sheet -------------------------------------------------------------------

@register(
    "sheet",
    """
    Spreadsheets: .xlsx, .xlsm, .ods, .csv, .tsv. No Excel needed.

    actions:
      list     the sheets and how big each one is (start here)
      read     a sheet as a table with column letters and row numbers;
               narrow it with `range` like "A1:F50", "C:C" or "10:20"
      find     every cell containing `query`, with its address
      write    create the file from `rows` (a list of rows, each a list of
               cells; or a list of objects, whose keys become the header).
               Strings starting with "=" become formulas. For several sheets
               pass `sheets`: {"Sheet name": rows, ...}. Overwrites the file.

    `formulas: true` on read shows the formula behind each value.
    """,
    {
        "path": {"type": "string", "description": "The spreadsheet file."},
        "action": {"type": "string", "enum": ["list", "read", "find", "write"],
                   "description": "What to do (default: read)."},
        "sheet": {"type": "string",
                  "description": "Sheet name, or its number counting from 1 (default: the first)."},
        "range": {"type": "string", "description": "For read: cells like A1:D20."},
        "query": {"type": "string", "description": "For find: text to look for."},
        "formulas": {"type": "boolean", "description": "For read: show formulas too."},
        "rows": {"type": "array", "items": {},
                 "description": "For write: rows, each a list of cell values."},
        "sheets": {"type": "object",
                   "description": "For write: {sheet name: rows} for several sheets."},
    },
    required=["path"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "sheet %s %s%s" % (
        a.get("action") or "read", a.get("path", "?"),
        " " + a["range"] if a.get("range") else ""),
)
def sheet(ctx, path, action=None, sheet=None, range=None, query=None,
          formulas=False, rows=None, sheets=None):
    # A model that sends rows and no action means "write"; one that sends a
    # query means "find". Guessing "read" for those wasted a turn each time.
    if not action:
        action = "write" if (rows is not None or sheets) else ("find" if query else "read")
    action = action.strip().lower()
    try:
        target = _target(ctx, path)
        if action == "write":
            return _sheet_write(ctx, target, rows, sheets, sheet)
        if not os.path.exists(target):
            return Result.fail("%s does not exist" % ctx.rel(target))
        book = sheetlib.Workbook(target)
        try:
            if action == "list":
                text = sheetlib.describe(book)
                return Result(text or "(no sheets)",
                              display=ui.c("  %d sheets" % len(book.sheet_names), "grey"))
            if action == "find":
                if not query:
                    return Result.fail("find needs a query")
                hits = sheetlib.find(book, query, sheet)
                text = "\n".join(hits) if hits else "no cell contains %r" % query
                return Result(text, display=ui.c("  %d cells" % len(hits), "grey"))
            name = book.resolve_sheet(sheet)
            nrows, ncols = book.dimensions(name)
            if not nrows:
                return Result("sheet %s is empty" % name)
            spec = range
            if not spec:
                last = min(nrows, sheetlib.RENDER_ROWS)
                spec = "A1:%s%d" % (sheetlib.col_letter(ncols - 1), last)
            r0, c0, grid, fmls = book.window(name, spec)
            body = sheetlib.table(r0, c0, grid, fmls,
                                         all_formulas=bool(formulas))
            shown_to = r0 + len(grid)
            note = ""
            if not range and nrows > shown_to:
                note = ("\n\n(rows %d-%d of %d; ask for range A%d:%s%d for more)"
                        % (r0 + 1, shown_to, nrows, shown_to + 1,
                           sheetlib.col_letter(ncols - 1),
                           min(nrows, shown_to + 200)))
            ctx.read_files[target] = os.path.getmtime(target)
            header = "Sheet %s (%d rows x %d columns)\n" % (name, nrows, ncols)
            return Result(header + body + note,
                          display=ui.c("  %s: %d rows" % (name, len(grid)), "grey"))
        finally:
            book.close()
    except office.OfficeError as exc:
        return Result.fail(str(exc))
    except (OSError, ValueError, KeyError) as exc:
        return Result.fail("cannot use %s: %s" % (path, exc))


def _sheet_write(ctx, target, rows, many, sheet_name):
    ext = office.kind(target)
    if ext not in (".xlsx", ".csv", ".tsv"):
        return Result.fail("sheet can write .xlsx, .csv or .tsv, not %s" % (ext or "a file with no extension"))
    if many:
        if isinstance(many, str):
            many = json.loads(many)
        if not isinstance(many, dict):
            return Result.fail("sheets must be an object: {sheet name: rows}")
        named = [(name, _rows_arg(r)) for name, r in many.items()]
    elif rows is not None:
        named = [(sheet_name or "Sheet1", _rows_arg(rows))]
    else:
        return Result.fail("write needs rows (or sheets)")
    if ext != ".xlsx" and len(named) > 1:
        return Result.fail("a %s file holds one sheet; use .xlsx for several" % ext)

    total = sum(len(r) for _n, r in named)
    preview = ui.c("  %s %s: %s" % ("overwrite" if os.path.exists(target) else "create",
                                    ctx.rel(target),
                                    ", ".join("%s (%d rows)" % (n, len(r)) for n, r in named)),
                   "byellow")
    first = named[0][1][:3]
    for row in first:
        preview += "\n" + ui.c("    " + " | ".join(sheetlib.show(sheetlib.coerce(v)) for v in row), "green")
    if not _confirm_write(ctx, target, preview):
        return Result.fail("user declined the write to %s" % ctx.rel(target))
    _prepare(ctx, target)
    if ext == ".xlsx":
        written = sheetlib.write_xlsx(target, named)
    else:
        written = sheetlib.write_csv(target, named[0][1], "\t" if ext == ".tsv" else ",")
    ctx.read_files[target] = os.path.getmtime(target)
    # Read it back: a claim of "wrote 40 rows" should be what the file holds.
    book = sheetlib.Workbook(target)
    try:
        check = sheetlib.describe(book)
    finally:
        book.close()
    return Result("Wrote %s: %s\n%s" % (
        ctx.rel(target), ", ".join("%s (%d rows)" % w for w in written), check),
        display=ui.c("  wrote %s, %d rows" % (ctx.rel(target), total), "grey"))


# --- doc ---------------------------------------------------------------------

@register(
    "doc",
    """
    Documents: PDF, Word (.docx), PowerPoint (.pptx), OpenDocument (.odt, .odp).

    actions:
      read     the text; for a PDF or a deck, `pages` picks pages or slides
               like "1-3,7"
      info     page count, title, author
      find     every line containing `query`, with its page
      write    create a .docx from `content` written in markdown: # headings,
               - and 1. lists, | tables |, **bold**, *italic*, `code`,
               ``` code blocks ```, > quotes. Overwrites the file.
               Also writes .md/.txt, and .pdf in a fixed report design.
               For a PDF give ONE of: `content` (markdown); `source`, a file
               to convert as it is (.md .docx .txt .html .xlsx .csv), which
               is instant, so never retype a file that exists; or `data`,
               an invoice.
    Invoice data: {"from": {"name", "address": [..], "tax_id"}, "to": {...},
    "number", "date", "due", "currency": "INR", "items": [{"description",
    "qty", "rate", "tax": 18}], "discount": "5%", "tax_split": ["CGST","SGST"],
    "payment": {..}, "notes"}. Amounts and totals are worked out for you. Never
    invent a number, date, rate or tax id: leave it out and say so.
    """,
    {
        "path": {"type": "string", "description": "The document."},
        "action": {"type": "string", "enum": ["read", "info", "find", "write"],
                   "description": "What to do (default: read)."},
        "pages": {"type": "string", "description": "For read/find: pages like 1-3,7."},
        "query": {"type": "string", "description": "For find: text to look for."},
        "content": {"type": "string", "description": "For write: the document in markdown."},
        "title": {"type": "string", "description": "For write: an optional title line."},
        "source": {"type": "string", "description": "For write to .pdf: the file to convert."},
        "data": {"type": "object", "description": "For write to .pdf: the invoice."},
    },
    required=["path"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "doc %s %s%s" % (a.get("action") or "read", a.get("path", "?"),
                                       " pages " + str(a["pages"]) if a.get("pages") else ""),
)
def doc(ctx, path, action=None, pages=None, query=None, content=None, title=None,
        source=None, data=None):
    if not action:
        action = "write" if content is not None or source or data else ("find" if query else "read")
    action = action.strip().lower()
    try:
        target = _target(ctx, path)
        ext = office.kind(target)
        if action == "write":
            if ext == ".pdf":
                return _pdf_write(ctx, target, content, title, source, data)
            return _doc_write(ctx, target, content, title)
        if not os.path.exists(target):
            return Result.fail("%s does not exist" % ctx.rel(target))
        if ext not in office.DOCUMENTS and ext not in office.LEGACY:
            return Result.fail("%s is not a document type doc reads; use read"
                               % ctx.rel(target))
        wanted = office.parse_pages(pages)

        if action == "info":
            return Result(_info(target, ext))

        text = office.extract(target, pages=wanted)
        ctx.read_files[target] = os.path.getmtime(target)
        if action == "find":
            if not query:
                return Result.fail("find needs a query")
            return _find(text, query)
        lines = text.count("\n") + 1
        cap = 400_000
        if len(text) > cap:
            text = text[:cap] + ("\n\n(cut at %d characters; ask for fewer pages)" % cap)
        return Result(text, display=ui.c("  %d lines" % lines, "grey"))
    except office.OfficeError as exc:
        return Result.fail(str(exc))
    except (OSError, ValueError) as exc:
        return Result.fail("cannot use %s: %s" % (path, exc))


def _info(target, ext):
    if ext == ".pdf":
        from ..office import pdf
        meta = pdf.info(target)
        return "\n".join("%s: %s" % kv for kv in meta.items())
    if ext in (".pptx", ".pptm"):
        from ..office import pptx
        return "Slides: %d" % pptx.slide_count(target)
    text = office.extract(target)
    words = len(text.split())
    return "Words: %d\nHeadings: %d" % (
        words, sum(1 for l in text.splitlines() if l.startswith("#")))


def _find(text, query):
    needle = query.lower()
    page = None
    hits = []
    for line in text.splitlines():
        if line.startswith("--- page ") or line.startswith("--- slide "):
            page = line.strip("- ").split(" of ")[0]
            continue
        if needle in line.lower():
            hits.append("%s: %s" % (page, line.strip()) if page else line.strip())
            if len(hits) >= 200:
                break
    if not hits:
        return Result("no line contains %r" % query)
    return Result("\n".join(hits), display=ui.c("  %d matches" % len(hits), "grey"))


def _pdf_write(ctx, target, content, title, source, data):
    from ..office import topdf
    if sum(x not in (None, "", {}) for x in (content, source, data)) != 1:
        return Result.fail("writing a PDF needs exactly one of content, source or data")
    if source:
        source = ctx.resolve(source)
        if not os.path.isfile(source):
            return Result.fail("%s does not exist" % ctx.rel(source))
    preview = ui.c("  %s %s%s" % ("overwrite" if os.path.exists(target) else "create", ctx.rel(target),
                                  " from " + ctx.rel(source) if source else ""), "byellow")
    if not _confirm_write(ctx, target, preview):
        return Result.fail("user declined the write to %s" % ctx.rel(target))
    _prepare(ctx, target)
    summary, notes = topdf.make(target, source=source, text=content, data=data, title=title)
    ctx.read_files[target] = os.path.getmtime(target)
    return Result("Wrote %s (%s). It was opened again and its words compared.%s" % (
        ctx.rel(target), summary, "".join("\nTell the user: " + n for n in notes)),
        display=ui.c("  wrote %s, %s" % (ctx.rel(target), summary), "grey"))


def _doc_write(ctx, target, content, title):
    ext = office.kind(target)
    if content is None:
        return Result.fail("write needs content")
    if ext not in (".docx", ".md", ".txt"):
        return Result.fail("doc writes .pdf, .docx, .md or .txt, not %s" % (ext or "a file with no extension"))
    preview_lines = content.strip().splitlines()[:12]
    preview = ui.c("  %s %s" % ("overwrite" if os.path.exists(target) else "create",
                                ctx.rel(target)), "byellow")
    for line in preview_lines:
        preview += "\n" + ui.c("    " + line, "green")
    if not _confirm_write(ctx, target, preview):
        return Result.fail("user declined the write to %s" % ctx.rel(target))
    _prepare(ctx, target)
    if ext == ".docx":
        from ..office import docx
        stats = docx.write(target, content, title=title)
        back = docx.read(target)
        summary = "%d paragraphs, %d tables, %d lists" % (
            stats["paragraphs"], stats["tables"], stats["lists"])
    else:
        body = ("# %s\n\n" % title if title else "") + content
        with open(target, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body if body.endswith("\n") else body + "\n")
        back = body
        summary = "%d lines" % body.count("\n")
    ctx.read_files[target] = os.path.getmtime(target)
    headings = [l for l in back.splitlines() if l.startswith("#")][:8]
    return Result("Wrote %s (%s). Headings as read back: %s" % (
        ctx.rel(target), summary, "; ".join(headings) or "none"),
        display=ui.c("  wrote %s, %s" % (ctx.rel(target), summary), "grey"))
