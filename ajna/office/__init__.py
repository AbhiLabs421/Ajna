"""Office documents, read and written with the standard library alone.

Excel, Word, PowerPoint, OpenDocument and PDF are what people actually hand
an agent: "summarise this report", "what is the total in column D", "turn
these notes into a Word file". The usual answer is four third-party packages.
Ajna's whole claim is that it needs none, so these are written from the file
formats themselves:

  xlsx / xlsm / docx / pptx   zip archives of XML (Office Open XML)
  ods / odt / odp             zip archives of XML (OpenDocument)
  csv / tsv                   the `csv` module
  pdf                         a small object parser, the stream filters, and
                              a text extractor that lays glyphs out by where
                              they sit on the page

Everything here is read-only on its input and refuses archives that would
expand past a fixed size, so a hostile file costs a bounded amount of work.

`extract(path)` is the single entry point the `read` tool uses: it returns
the document as plain text, or raises `OfficeError` with a sentence a person
can act on.
"""

import os

# Formats this package understands, by extension.
SPREADSHEETS = (".xlsx", ".xlsm", ".ods", ".csv", ".tsv")
DOCUMENTS = (".pdf", ".docx", ".docm", ".pptx", ".pptm", ".odt", ".odp")
READABLE = SPREADSHEETS + DOCUMENTS

# Binary formats that look like ours but are not: say so instead of guessing.
LEGACY = {
    ".xls": "an old binary Excel file (.xls). Save it as .xlsx or .csv first.",
    ".doc": "an old binary Word file (.doc). Save it as .docx or .pdf first.",
    ".ppt": "an old binary PowerPoint file (.ppt). Save it as .pptx or .pdf first.",
}

# Formats that hold structure a plain-text `write` would destroy.
STRUCTURED = (".xlsx", ".xlsm", ".ods", ".pdf", ".docx", ".docm",
              ".pptx", ".pptm", ".odt", ".odp", ".xls", ".doc", ".ppt")


class OfficeError(Exception):
    """A document that cannot be read, with the reason in plain words."""


def kind(path):
    return os.path.splitext(path)[1].lower()


def is_office(path):
    ext = kind(path)
    return ext in READABLE and ext not in (".csv", ".tsv") or ext in LEGACY


def extract(path, pages=None):
    """The whole document as text. `pages` (a set of 1-based numbers) limits
    a PDF or a presentation to those pages or slides."""
    ext = kind(path)
    if ext in LEGACY:
        raise OfficeError("%s is %s" % (os.path.basename(path), LEGACY[ext]))
    if ext in (".xlsx", ".xlsm", ".ods", ".csv", ".tsv"):
        from . import sheets
        return sheets.render_all(path)
    if ext in (".docx", ".docm"):
        from . import docx
        return docx.read(path)
    if ext in (".pptx", ".pptm"):
        from . import pptx
        return pptx.read(path, pages=pages)
    if ext in (".odt", ".odp"):
        from . import odf
        return odf.read_text(path)
    if ext == ".pdf":
        from . import pdf
        return pdf.read(path, pages=pages)
    raise OfficeError("%s is not a document format ajna reads" % ext)


def parse_pages(spec):
    """'1-3,7' -> {1, 2, 3, 7}. None or '' -> None (all pages)."""
    if spec is None or spec == "" or spec == "all":
        return None
    if isinstance(spec, int):
        return {spec}
    if isinstance(spec, (list, tuple)):
        return {int(p) for p in spec}
    wanted = set()
    for part in str(spec).replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            lo, _, hi = part.partition("-")
            lo = int(lo) if lo else 1
            hi = int(hi) if hi else lo + 999
            if hi < lo:
                lo, hi = hi, lo
            wanted.update(range(lo, min(hi, lo + 5000) + 1))
        else:
            wanted.add(int(part))
    return wanted or None
