"""Spreadsheets: .xlsx/.xlsm and .ods read, .csv/.tsv read and written,
.xlsx written.

A sheet comes back as a grid of Python values -- str, int, float, bool,
datetime, or None for an empty cell -- addressed the way a person addresses
it, by column letter and row number. Dates are the one thing a reader must
work for: Excel stores them as day counts and says "this is a date" only in
the number format of the cell's style, so the styles part is read too.
"""

import csv
import datetime
import io
import os
import re

from . import OfficeError, kind
from .. import capped
from .package import (Archive, attr, child, children, descendants, escape,
                      local, refuse_doctype, rel_id, write_zip)

MAX_CELLS = 2_000_000          # read no further than this, whatever the file says
MAX_REPEAT = 1000              # ODS "repeated" runs beyond this are padding
RENDER_ROWS = 200              # rows shown per sheet when reading a whole file
CELL_WIDTH = 60                # characters of one cell shown in a table


# --- addressing --------------------------------------------------------------

def col_letter(index):
    """0 -> 'A', 25 -> 'Z', 26 -> 'AA'."""
    index += 1
    out = ""
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(65 + rem) + out
    return out


def col_index(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


_REF = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d+)$")


def split_ref(ref):
    """'B12' -> (row 11, col 1), zero-based."""
    m = _REF.match(ref.strip())
    if not m:
        raise OfficeError("%r is not a cell reference like B12" % ref)
    return int(m.group(2)) - 1, col_index(m.group(1))


def parse_range(spec):
    """'A1:C10' -> (r0, c0, r1, c1) inclusive, zero-based. Also accepts a
    whole column ('B' or 'B:D'), a whole row ('3:5'), or a single cell."""
    if not spec:
        return None
    spec = spec.replace(" ", "").split("!")[-1]
    lo, _, hi = spec.partition(":")
    hi = hi or lo

    def side(part, is_end):
        if re.match(r"^\$?[A-Za-z]{1,3}$", part):
            c = col_index(part.strip("$"))
            return (10 ** 9 if is_end else 0), c
        if re.match(r"^\d+$", part):
            return int(part) - 1, (10 ** 6 if is_end else 0)
        return split_ref(part)

    r0, c0 = side(lo, False)
    r1, c1 = side(hi, True)
    return min(r0, r1), min(c0, c1), max(r0, r1), max(c0, c1)


# --- xlsx --------------------------------------------------------------------

# Built-in number formats that are dates or times (ECMA-376 18.8.30).
_DATE_FORMAT_IDS = set(range(14, 23)) | {45, 46, 47} | set(range(27, 37)) | set(range(50, 59))


def _is_date_code(code):
    """Whether a custom number format code displays a date or time."""
    code = re.sub(r'"[^"]*"', "", code)          # quoted literals
    code = re.sub(r"\[[^\]]*\]", "", code)       # [Red], [$-409], [h]
    code = re.sub(r"\\.", "", code)              # escaped characters
    code = code.split(";")[0].lower()
    if "general" in code:
        return False
    return bool(re.search(r"[dmyhs]", code))


def _excel_date(serial, date1904):
    try:
        serial = float(serial)
    except (TypeError, ValueError):
        return serial
    base = datetime.datetime(1904, 1, 1) if date1904 else datetime.datetime(1899, 12, 30)
    # Stored as binary floating point: 14:30 comes back as 14:29:59.9999.
    seconds = round(serial * 86400)
    if 0 <= serial < 1:
        # A fraction of a day on its own is a time of day.
        return (datetime.datetime.min + datetime.timedelta(seconds=seconds)).time()
    if not date1904 and serial < 60:
        # Excel's 1900 leap-year bug: days before 1 March 1900 are off by one.
        seconds += 86400
    try:
        value = base + datetime.timedelta(seconds=seconds)
    except OverflowError:
        return serial
    if seconds % 86400 == 0:
        return value.date()
    return value


def _number(text):
    try:
        if re.match(r"^-?\d+$", text):
            return int(text)
        value = float(text)
        if value.is_integer() and abs(value) < 1e15 and "e" not in text.lower():
            return int(value)
        return value
    except ValueError:
        return text


class Workbook:
    """Sheets of a workbook, loaded on demand."""

    def __init__(self, path):
        self.path = path
        self.kind = kind(path)
        self._grids = {}
        self._formulas = {}
        self._dims = {}
        if self.kind in (".xlsx", ".xlsm"):
            self._open_xlsx()
        elif self.kind == ".ods":
            self._open_ods()
        elif self.kind in (".csv", ".tsv"):
            self.sheet_names = [_csv_sheet_name(path)]
        else:
            raise OfficeError("%s is not a spreadsheet ajna reads (xlsx, xlsm, "
                              "ods, csv, tsv)" % path)

    # -- xlsx ------------------------------------------------------------

    def _open_xlsx(self):
        self.archive = Archive(self.path)
        book_part = "xl/workbook.xml"
        rels = self.archive.rels("_rels/.rels")
        for rtype, target in rels.values():
            if rtype == "officeDocument":
                book_part = target
        book = self.archive.xml(book_part)
        pr = child(book, "workbookPr")
        self.date1904 = attr(pr, "date1904", "0") in ("1", "true")
        book_rels = self.archive.rels(book_part)
        self._parts = {}
        self.sheet_names = []
        sheets = child(book, "sheets")
        for sheet in (children(sheets, "sheet") if sheets is not None else []):
            name = attr(sheet, "name", "Sheet")
            rid = rel_id(sheet)
            if rid in book_rels and book_rels[rid][0] == "worksheet":
                self.sheet_names.append(name)
                self._parts[name] = book_rels[rid][1]
        self._shared = self._shared_strings(book_rels)
        self._date_styles = self._styles(book_rels)

    def _shared_strings(self, book_rels):
        part = next((t for k, t in book_rels.values() if k == "sharedStrings"),
                    "xl/sharedStrings.xml")
        tree = self.archive.maybe_xml(part)
        if tree is None:
            return []
        strings = []
        for si in children(tree, "si"):
            strings.append(_inline_text(si))
        return strings

    def _styles(self, book_rels):
        part = next((t for k, t in book_rels.values() if k == "styles"),
                    "xl/styles.xml")
        tree = self.archive.maybe_xml(part)
        dates = set()
        if tree is None:
            return dates
        custom = {}
        fmts = child(tree, "numFmts")
        for fmt in (children(fmts, "numFmt") if fmts is not None else []):
            try:
                custom[int(attr(fmt, "numFmtId"))] = attr(fmt, "formatCode", "")
            except (TypeError, ValueError):
                pass
        xfs = child(tree, "cellXfs")
        for i, xf in enumerate(children(xfs, "xf") if xfs is not None else []):
            try:
                fid = int(attr(xf, "numFmtId", "0"))
            except ValueError:
                continue
            if fid in custom:
                if _is_date_code(custom[fid]):
                    dates.add(i)
            elif fid in _DATE_FORMAT_IDS:
                dates.add(i)
        return dates

    def _stream_xlsx(self, name):
        """Yield (row, col, value, formula) one cell at a time.

        Rows are parsed as they arrive and dropped once read, so memory holds
        one row of XML, not the sheet: the 20,000-row test sheet went from a
        112 MB peak to a few MB."""
        import xml.etree.ElementTree as ET
        where = "%s:%s" % (self.path, self._parts[name])
        fh = self.archive.stream(self._parts[name])
        parser = ET.XMLPullParser(events=("start", "end"))
        holder = None
        next_row = cells = 0
        first = True
        try:
            while True:
                chunk = fh.read(1 << 16)
                if first:
                    refuse_doctype(chunk, where)
                    first = False
                if not chunk:
                    break
                try:
                    parser.feed(chunk)
                    events = list(parser.read_events())
                except ET.ParseError as exc:
                    raise OfficeError("%s is damaged: %s" % (where, exc))
                for event, el in events:
                    tag = local(el.tag)
                    if event == "start":
                        if tag == "sheetData":
                            holder = el
                        continue
                    if tag != "row":
                        continue
                    r = attr(el, "r")
                    r = int(r) - 1 if r and r.isdigit() else next_row
                    next_row = r + 1
                    next_col = 0
                    for c in el:
                        if local(c.tag) != "c":
                            continue
                        cells += 1
                        if cells > MAX_CELLS:
                            return
                        ref = attr(c, "r")
                        if ref:
                            _r, col = split_ref(ref)
                        else:
                            col = next_col
                        next_col = col + 1
                        f = child(c, "f")
                        yield (r, col, self._xlsx_value(c),
                               "=" + f.text if f is not None and f.text else None)
                    if holder is not None:
                        holder.remove(el)      # the only child left: O(1)
                    else:
                        el.clear()
        finally:
            fh.close()

    def _scan_xlsx(self, name, keep=None):
        """(cells kept, formulas kept, (rows, cols)) in one pass; `keep(r, c)`
        decides what is stored, the size is counted from everything."""
        grid, formulas = {}, {}
        max_r = max_c = -1
        for r, c, value, formula in self._stream_xlsx(name):
            has_value = value is not None and value != ""
            if has_value or formula:
                if r > max_r:
                    max_r = r
                if c > max_c:
                    max_c = c
                if keep is None or keep(r, c):
                    if has_value:
                        grid[(r, c)] = value
                    if formula:
                        formulas[(r, c)] = formula
        dims = (max_r + 1, max_c + 1) if max_r >= 0 else (0, 0)
        self._dims[name] = dims
        return grid, formulas, dims

    def _load_xlsx(self, name):
        grid, formulas, _dims = self._scan_xlsx(name)
        self._formulas[name] = formulas
        return grid

    def _xlsx_value(self, c):
        t = attr(c, "t", "n")
        v = child(c, "v")
        text = v.text if v is not None and v.text is not None else None
        if t == "s":
            try:
                return self._shared[int(text)]
            except (TypeError, ValueError, IndexError):
                return None
        if t == "inlineStr":
            is_ = child(c, "is")
            return _inline_text(is_) if is_ is not None else None
        if text is None:
            return None
        if t in ("str", "e"):
            return text
        if t == "b":
            return text.strip() in ("1", "true")
        if t == "d":
            try:
                return datetime.datetime.fromisoformat(text.replace("Z", ""))
            except ValueError:
                return text
        value = _number(text)
        style = attr(c, "s")
        if style is not None and style.isdigit() and int(style) in self._date_styles:
            return _excel_date(value, self.date1904)
        return value

    # -- ods -------------------------------------------------------------

    def _open_ods(self):
        self.archive = Archive(self.path)
        content = self.archive.xml("content.xml")
        self._ods_tables = {}
        self.sheet_names = []
        for table in descendants(content, "table"):
            # Tables nested inside cells are not sheets.
            name = attr(table, "name", "Sheet%d" % (len(self.sheet_names) + 1))
            if name in self._ods_tables:
                continue
            self._ods_tables[name] = table
            self.sheet_names.append(name)

    def _load_ods(self, name):
        table = self._ods_tables[name]
        grid = {}
        formulas = {}
        r = 0
        cells = 0
        rows = [e for e in table.iter() if local(e.tag) == "table-row"]
        for row in rows:
            raw_repeat = int(attr(row, "number-rows-repeated", "1"))
            row_repeat = min(raw_repeat, MAX_REPEAT)
            values = []
            for cell in row:
                if local(cell.tag) not in ("table-cell", "covered-table-cell"):
                    continue
                repeat = min(int(attr(cell, "number-columns-repeated", "1")), MAX_REPEAT)
                value = _ods_value(cell)
                f = attr(cell, "formula")
                values.append((value, f, repeat))
            any_value = any(v is not None for v, _f, _n in values)
            if any_value:
                for _ in range(row_repeat):
                    col = 0
                    for value, f, repeat in values:
                        for _k in range(repeat):
                            if value is not None:
                                grid[(r, col)] = value
                                cells += 1
                            if f:
                                formulas[(r, col)] = "=" + re.sub(
                                    r"^[a-z]+:", "", f).lstrip("=")
                            col += 1
                    r += 1
                    if cells > MAX_CELLS:
                        break
            else:
                # Empty padding rows cost nothing to skip, however many.
                r += raw_repeat
        self._formulas[name] = formulas
        return grid

    # -- csv -------------------------------------------------------------

    def _load_csv(self):
        raw = _read_capped(self.path)
        text = _decode(raw)
        sample = text[:20000]
        delimiter = "\t" if self.kind == ".tsv" else None
        if delimiter is None:
            try:
                delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
            except csv.Error:
                delimiter = ","
        grid = {}
        for r, row in enumerate(csv.reader(io.StringIO(text), delimiter=delimiter)):
            for c, value in enumerate(row):
                if value != "":
                    grid[(r, c)] = _number(value) if _looks_numeric(value) else value
            if len(grid) > MAX_CELLS:
                break
        self._formulas[self.sheet_names[0]] = {}
        return grid

    # -- shared ----------------------------------------------------------

    def resolve_sheet(self, sheet):
        if sheet is None or sheet == "":
            return self.sheet_names[0] if self.sheet_names else None
        if isinstance(sheet, int) or (isinstance(sheet, str) and sheet.isdigit()):
            i = int(sheet)
            # Accept 1-based numbers; a 0 can only mean the first sheet.
            i = i - 1 if i >= 1 else 0
            if 0 <= i < len(self.sheet_names):
                return self.sheet_names[i]
        for name in self.sheet_names:
            if name == sheet:
                return name
        for name in self.sheet_names:
            if name.lower() == str(sheet).lower():
                return name
        raise OfficeError("no sheet named %r; the sheets are: %s"
                          % (sheet, ", ".join(self.sheet_names)))

    def grid(self, sheet=None):
        name = self.resolve_sheet(sheet)
        if name is None:
            return {}
        if name not in self._grids:
            if self.kind in (".xlsx", ".xlsm"):
                self._grids[name] = self._load_xlsx(name)
            elif self.kind == ".ods":
                self._grids[name] = self._load_ods(name)
            else:
                self._grids[name] = self._load_csv()
        return self._grids[name]

    def formulas(self, sheet=None):
        name = self.resolve_sheet(sheet)
        self.grid(name)
        return self._formulas.get(name, {})

    def dimensions(self, sheet=None):
        name = self.resolve_sheet(sheet)
        if name in self._dims:
            return self._dims[name]
        if self.kind in (".xlsx", ".xlsm") and name not in self._grids:
            return self._scan_xlsx(name, keep=lambda r, c: False)[2]
        # A formula with no saved result still occupies its cell.
        keys = set(self.grid(sheet)) | set(self.formulas(sheet))
        if not keys:
            return 0, 0
        return (max(r for r, _ in keys) + 1, max(c for _, c in keys) + 1)

    def window(self, sheet=None, cell_range=None):
        """(first row, first col, [[value, ...]], formulas) for a range,
        trimmed to where there is data. A sheet not already loaded whole is
        streamed, keeping only the cells inside the range."""
        name = self.resolve_sheet(sheet)
        if name is None:
            return 0, 0, [], {}
        if self.kind in (".xlsx", ".xlsm") and name not in self._grids:
            bounds = parse_range(cell_range) if cell_range else None
            if bounds:
                a, b, c, d = bounds
                keep = lambda r, col: a <= r <= c and b <= col <= d  # noqa: E731
            else:
                keep = None
            grid, formulas, (nrows, ncols) = self._scan_xlsx(name, keep)
            if keep is None:
                self._grids[name] = grid
                self._formulas[name] = formulas
        else:
            grid = self.grid(name)
            formulas = self.formulas(name)
            nrows, ncols = self.dimensions(name)
        r0, c0, rows = self._cut(grid, nrows, ncols, cell_range)
        return r0, c0, rows, formulas

    def rows(self, sheet=None, cell_range=None):
        """(first row index, first col index, [[value, ...], ...]) for a range,
        trimmed to where there is data."""
        return self.window(sheet, cell_range)[:3]

    @staticmethod
    def _cut(grid, nrows, ncols, cell_range):
        if not nrows:
            return 0, 0, []
        r0, c0, r1, c1 = 0, 0, nrows - 1, ncols - 1
        if cell_range:
            a, b, c, d = parse_range(cell_range)
            r0, c0 = max(a, 0), max(b, 0)
            r1, c1 = min(c, nrows - 1), min(d, ncols - 1)
        if r1 < r0 or c1 < c0:
            return r0, c0, []
        out = [[grid.get((r, c)) for c in range(c0, c1 + 1)]
               for r in range(r0, r1 + 1)]
        return r0, c0, out

    def close(self):
        archive = getattr(self, "archive", None)
        if archive is not None:
            archive.close()


def _inline_text(element):
    """Text of a shared or inline string: its own <t>, or the <t> of each
    rich-text run. Phonetic guides (<rPh>) are skipped -- they repeat the
    text in another script."""
    parts = []
    for e in element:
        name = local(e.tag)
        if name == "t":
            parts.append(e.text or "")
        elif name == "r":
            t = child(e, "t")
            if t is not None:
                parts.append(t.text or "")
    return "".join(parts)


def _ods_value(cell):
    vtype = attr(cell, "value-type")
    if vtype in ("float", "percentage", "currency"):
        return _number(attr(cell, "value", "") or "") if attr(cell, "value") else None
    if vtype == "date":
        text = attr(cell, "date-value", "")
        try:
            value = datetime.datetime.fromisoformat(text)
            return value.date() if len(text) <= 10 else value
        except ValueError:
            return text or None
    if vtype == "time":
        return attr(cell, "time-value")
    if vtype == "boolean":
        return attr(cell, "boolean-value", "false") == "true"
    paragraphs = [_odf_inline(p) for p in cell if local(p.tag) == "p"]
    text = "\n".join(paragraphs)
    return text if text else None


def _odf_inline(element):
    out = [element.text or ""]
    for e in element:
        name = local(e.tag)
        if name == "s":
            out.append(" " * int(attr(e, "c", "1")))
        elif name == "tab":
            out.append("\t")
        elif name == "line-break":
            out.append("\n")
        else:
            out.append(_odf_inline(e))
        out.append(e.tail or "")
    return "".join(out)


def _read_capped(path, cap=64 * 1024 * 1024):
    with open(path, "rb") as fh:
        data = capped.read(fh, cap)
    if len(data) > cap:
        raise OfficeError("%s is over %d MB; read it with offset/limit instead"
                          % (path, cap // (1024 * 1024)))
    return data


def _decode(raw):
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("cp1252", "replace")


def _looks_numeric(value):
    # Leading zeros (postcodes, IDs) stay text: 007 is not 7.
    return bool(re.match(r"^-?(0|[1-9]\d*)(\.\d+)?$", value.strip())) and len(value) < 16


def _csv_sheet_name(path):
    return os.path.splitext(os.path.basename(path))[0] or "Sheet1"


# --- display -----------------------------------------------------------------

def show(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        text = repr(value)
        return text[:-2] if text.endswith(".0") else text
    if isinstance(value, datetime.datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    text = str(value).replace("\r", "").replace("\n", " / ").replace("|", "\\|")
    if len(text) > CELL_WIDTH:
        text = text[:CELL_WIDTH - 1] + "…"
    return text


def table(first_row, first_col, rows, formulas=None, all_formulas=False):
    """A grid as a markdown table with Excel's column letters and row
    numbers, so the model can name a cell back exactly."""
    if not rows:
        return "(no data in this range)"
    # A formula with no saved result (written by a program, never opened in
    # Excel) would otherwise show as an empty cell.
    width = max(len(r) for r in rows)
    header = ["", *[col_letter(first_col + i) for i in range(width)]]
    lines = ["| " + " | ".join(header) + " |",
             "|" + "---|" * len(header)]
    for i, row in enumerate(rows):
        r = first_row + i
        cells = []
        for j in range(width):
            value = row[j] if j < len(row) else None
            text = show(value)
            if formulas and (r, first_col + j) in formulas and (
                    all_formulas or not text):
                text = (text + " " if text else "") + "`%s`" % formulas[(r, first_col + j)]
            cells.append(text)
        lines.append("| %d | %s |" % (r + 1, " | ".join(cells)))
    return "\n".join(lines)


def describe(book):
    lines = []
    for name in book.sheet_names:
        nrows, ncols = book.dimensions(name)
        if nrows:
            lines.append("- %s: %d rows x %d columns (A1:%s%d)"
                         % (name, nrows, ncols, col_letter(ncols - 1), nrows))
        else:
            lines.append("- %s: empty" % name)
    return "\n".join(lines)


def render_all(path, max_rows=RENDER_ROWS):
    """Every sheet, each capped at `max_rows`, as text for the `read` tool."""
    book = Workbook(path)
    try:
        out = []
        for name in book.sheet_names:
            # One pass: the first rows are kept, the size is counted.
            r0, c0, rows, formulas = book.window(name, "1:%d" % max_rows)
            nrows, ncols = book.dimensions(name)
            out.append("## Sheet: %s (%d rows x %d columns)" % (name, nrows, ncols))
            if not nrows:
                out.append("(empty)")
                continue
            last = min(nrows, max_rows)
            out.append(table(r0, c0, rows, formulas))
            if nrows > last:
                out.append("(%d more rows; use the `sheet` tool with a range "
                           "like A%d:%s%d)" % (nrows - last, last + 1,
                                              col_letter(ncols - 1),
                                              min(nrows, last + max_rows)))
            out.append("")
        return "\n".join(out).rstrip() or "(workbook has no sheets)"
    finally:
        book.close()


def find(book, query, sheet=None, limit=200):
    """Cells whose shown value contains `query` (case-insensitive)."""
    needle = str(query).lower()
    names = [book.resolve_sheet(sheet)] if sheet else book.sheet_names
    hits = []
    for name in names:
        if book.kind in (".xlsx", ".xlsm") and name not in book._grids:
            cells = ((r, c, v) for r, c, v, _f in book._stream_xlsx(name))
        else:
            grid = book.grid(name)
            cells = ((r, c, grid[(r, c)]) for (r, c) in sorted(grid))
        for r, c, value in cells:
            if value is not None and needle in show(value).lower():
                hits.append("%s!%s%d: %s" % (name, col_letter(c), r + 1, show(value)))
                if len(hits) >= limit:
                    return hits
    return hits


# --- writing -----------------------------------------------------------------

_BAD_SHEET_CHARS = re.compile(r"[\[\]:*?/\\]")


def clean_sheet_name(name, taken):
    name = _BAD_SHEET_CHARS.sub("_", str(name or "Sheet")).strip("'") or "Sheet"
    name = name[:31]
    base, n = name, 2
    while name.lower() in taken:
        suffix = " (%d)" % n
        name = base[:31 - len(suffix)] + suffix
        n += 1
    taken.add(name.lower())
    return name


class Text(str):
    """A string to be stored as it is: never a number, a date or a formula."""


def coerce(value):
    """Turn a JSON-ish value from the model into what a cell should hold.
    Numbers that arrive as strings become numbers, except ones with leading
    zeros, which are identifiers and keep them."""
    if isinstance(value, str) and not isinstance(value, Text):
        stripped = value.strip()
        if _looks_numeric(stripped):
            return _number(stripped)
        if stripped.lower() in ("true", "false"):
            return stripped.lower() == "true"
        if re.match(r"^\d{4}-\d{2}-\d{2}$", stripped):
            try:
                return datetime.date.fromisoformat(stripped)
            except ValueError:
                pass
        if re.match(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?$", stripped):
            try:
                return datetime.datetime.fromisoformat(stripped)
            except ValueError:
                pass
    return value


def write_xlsx(path, sheets, bold_header=True, looks=None):
    """Write a workbook. `sheets` is [(name, rows)], rows a list of lists.
    A string starting with '=' is stored as a formula, unless it is a Text.

    `looks` makes a sheet a table to work in: one dict per sheet with `widths`
    and `choices` ({column: allowed values}), for a coloured heading that
    stays in view, borders, wrapped text, filters and drop-downs."""
    taken = set()
    named = [(clean_sheet_name(name, taken), rows) for name, rows in sheets]
    if not named:
        named = [("Sheet1", [])]

    parts = {}
    overrides = []
    rels = []
    entries = []
    for i, (name, rows) in enumerate(named, 1):
        parts["xl/worksheets/sheet%d.xml" % i] = _sheet_xml(rows, bold_header, looks[i - 1] if looks else None)
        overrides.append('<Override PartName="/xl/worksheets/sheet%d.xml" '
                         'ContentType="application/vnd.openxmlformats-officedocument.'
                         'spreadsheetml.worksheet+xml"/>' % i)
        rels.append('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/'
                    'officeDocument/2006/relationships/worksheet" '
                    'Target="worksheets/sheet%d.xml"/>' % (i, i))
        entries.append('<sheet name="%s" sheetId="%d" r:id="rId%d"/>'
                       % (escape(name), i, i))
    n = len(named)
    rels.append('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/'
                'officeDocument/2006/relationships/styles" Target="styles.xml"/>' % (n + 1))

    parts["[Content_Types].xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-'
        'officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-'
        'officedocument.spreadsheetml.styles+xml"/>'
        + "".join(overrides) + '</Types>')
    parts["_rels/.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/'
        '2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    parts["xl/workbook.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets>' + "".join(entries) + '</sheets></workbook>')
    parts["xl/_rels/workbook.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(rels) + '</Relationships>')
    parts["xl/styles.xml"] = _STYLES
    write_zip(path, parts)
    return [(name, len(rows)) for name, rows in named]


# Style 0 plain, 1 bold (headers), 2 date, 3 date-time, 4 table heading, 5 table cell.
_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm:ss"/></numFmts>'
    '<fonts count="3"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font></fonts>'
    '<fills count="3"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E79"/><bgColor indexed="64"/></patternFill></fill></fills>'
    '<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>'
    '<border>' + "".join('<%s style="thin"><color rgb="FFBFBFBF"/></%s>' % (side, side)
                         for side in ("left", "right", "top", "bottom")) + '<diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="6">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
    '<xf numFmtId="14" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="0" fontId="2" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" '
    'applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1">'
    '<alignment vertical="top" wrapText="1"/></xf>'
    '</cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    '</styleSheet>')


def _serial(value):
    if isinstance(value, datetime.datetime):
        delta = value - datetime.datetime(1899, 12, 30)
    else:
        delta = datetime.datetime(value.year, value.month, value.day) - datetime.datetime(1899, 12, 30)
    return delta.days + delta.seconds / 86400.0


def _sheet_xml(rows, bold_header, look=None):
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">']
    widths = {}
    for row in rows:
        for c, value in enumerate(row if isinstance(row, (list, tuple)) else [row]):
            widths[c] = max(widths.get(c, 0), min(len(show(value)), 60))
    if look:
        widths = {}
        out.append('<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
                   'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>'
                   + "".join('<col min="%d" max="%d" width="%s" customWidth="1"/>' % (c, c, w)
                             for c, w in enumerate(look["widths"], 1)) + "</cols>")
    if widths:
        out.append("<cols>")
        for c in sorted(widths):
            out.append('<col min="%d" max="%d" width="%.1f" customWidth="1"/>'
                       % (c + 1, c + 1, max(8.0, widths[c] * 1.1 + 2)))
        out.append("</cols>")
    out.append("<sheetData>")
    for r, row in enumerate(rows):
        if not isinstance(row, (list, tuple)):
            row = [row]
        cells = []
        for c, value in enumerate(row):
            ref = "%s%d" % (col_letter(c), r + 1)
            value = coerce(value)
            header = bold_header and r == 0 and isinstance(value, str)
            style = ' s="1"' if header else ""
            if look:
                style = ' s="4"' if r == 0 else ' s="5"'
            if value is None or value == "":
                if look:
                    cells.append('<c r="%s"%s/>' % (ref, style))
                continue
            if isinstance(value, bool):
                cells.append('<c r="%s" t="b"%s><v>%d</v></c>' % (ref, style, value))
            elif isinstance(value, float) and value != value or value in (
                    float("inf"), float("-inf")):
                cells.append('<c r="%s" t="inlineStr"><is><t>%s</t></is></c>'
                             % (ref, value))
            elif isinstance(value, (int, float)):
                cells.append('<c r="%s"%s><v>%r</v></c>' % (ref, style, value))
            elif isinstance(value, datetime.datetime):
                cells.append('<c r="%s" s="3"><v>%r</v></c>' % (ref, _serial(value)))
            elif isinstance(value, datetime.date):
                cells.append('<c r="%s" s="2"><v>%r</v></c>' % (ref, _serial(value)))
            elif (isinstance(value, str) and value.startswith("=") and len(value) > 1
                  and not isinstance(value, Text)):
                cells.append('<c r="%s"%s><f>%s</f></c>' % (ref, style, escape(value[1:])))
            else:
                text = escape(value if isinstance(value, str) else str(value))
                space = ' xml:space="preserve"' if text != text.strip() else ""
                cells.append('<c r="%s" t="inlineStr"%s><is><t%s>%s</t></is></c>'
                             % (ref, style, space, text))
        out.append('<row r="%d">%s</row>' % (r + 1, "".join(cells)))
    out.append("</sheetData>")
    if look and rows:
        out.append('<autoFilter ref="A1:%s%d"/>' % (col_letter(len(rows[0]) - 1), len(rows)))
        choices = look.get("choices") or {}
        if choices:
            out.append('<dataValidations count="%d">' % len(choices))
            for c, allowed in sorted(choices.items()):
                out.append('<dataValidation type="list" allowBlank="1" showErrorMessage="1" '
                           'sqref="%s2:%s%d"><formula1>"%s"</formula1></dataValidation>'
                           % (col_letter(c), col_letter(c), max(len(rows), 2) + 200, escape(",".join(allowed))))
            out.append("</dataValidations>")
    out.append("</worksheet>")
    return "".join(out)


def write_csv(path, rows, delimiter=","):
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh, delimiter=delimiter)
        for row in rows:
            writer.writerow(["" if v is None else v
                             for v in (row if isinstance(row, (list, tuple)) else [row])])
    return [(_csv_sheet_name(path), len(rows))]
