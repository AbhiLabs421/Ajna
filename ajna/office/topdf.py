"""Turn a file, or an invoice's data, into a PDF: `ajna pdf FILE [OUT]`.

No model is involved, so nothing is rewritten on the way, and a page takes
milliseconds. After writing, the PDF is opened again with ajna's own reader
and the words are compared: a word that did not make it is reported.
"""

import os
import re
import zipfile

from . import OfficeError, extract, kind
from . import pdfwrite

SOURCES = (".md", ".markdown", ".txt", ".html", ".htm", ".docx", ".odt", ".csv", ".tsv", ".xlsx", ".xlsm",
           ".ods", ".json")
ROWS = 5000


def is_ours(path):
    """True if the file at `path` is a PDF that ajna made (safe to replace)."""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, os.path.getsize(path) - 400000))
            return b"/Producer (%s)" % pdfwrite.PRODUCER.encode() in fh.read()
    except OSError:
        return False


def _sheet_text(path):
    from . import sheets
    book, out, notes = sheets.Workbook(path), [], []
    try:
        for name in book.sheet_names:
            total, columns = book.dimensions(name)
            if not total or not columns:
                continue
            rows = book.window(name, "1:%d" % min(total, ROWS))[2]
            rows = [[("" if v is None else sheets.show(v)).replace("|", "\\|").replace("\n", " ") for v in r]
                    for r in rows]
            rows = [r for r in rows if any(c.strip() for c in r)]
            if not rows:
                continue
            if len(book.sheet_names) > 1:
                out.append("## " + name)
            out += ["| " + " | ".join(r) + " |" for r in rows] + [""]
            if total > ROWS:
                notes.append("only the first %d of %d rows of %s" % (ROWS, total, name))
    finally:
        book.close()
    return "\n".join(out), notes


def markdown_of(path):
    """(markdown, title, notes) for a file that can become a report."""
    ext, notes = kind(path), []
    name = os.path.splitext(os.path.basename(path))[0]
    if ext in (".csv", ".tsv", ".xlsx", ".xlsm", ".ods"):
        text, notes = _sheet_text(path)
        return text, name, notes
    if ext in (".docx", ".odt"):
        with zipfile.ZipFile(path) as box:
            pictures = sum(n.startswith(("word/media/", "Pictures/")) and not n.endswith("/") for n in box.namelist())
        if pictures:
            notes.append("%d picture%s in the document left out" % (pictures, "" if pictures == 1 else "s"))
        return extract(path), None, notes
    with open(path, "rb") as fh:
        raw = fh.read()
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", "replace")
    if ext in (".html", ".htm"):
        from ..library import _html_text
        text = _html_text(text)
        notes.append("only the words of the page, not its design")
    if ext == ".txt":                               # keep the line breaks the author chose
        text = "\n\n".join(re.sub(r"([\\`*_#|>\[\]])", r"\\\1", p) if p.strip() else "" for p in text.splitlines())
    pictures = len(re.findall(r"!\[[^\]]*\]\(", text))
    if pictures:
        notes.append("%d picture%s left out" % (pictures, "" if pictures == 1 else "s"))
    return text, None, notes


def make(out, source=None, text=None, data=None, title=None):
    """Write the PDF. Returns (one-line summary, [things worth knowing])."""
    if kind(out) != ".pdf":
        raise OfficeError("the output must end in .pdf")
    notes = []
    if source and kind(source) == ".json":
        with open(source, encoding="utf-8-sig") as fh:
            data = fh.read()
    if data is not None:
        from . import invoice
        done = invoice.write(out, data)
        inv = invoice.work_out(data)
        lost = pdfwrite.missing_text(out, inv["from"] + inv["to"] + [i["description"] for i in inv["items"]]
                                     + [inv["notes"], inv["terms"]])
        notes += done["warnings"]
        what = "invoice, total %s" % done["total"]
    else:
        if source:
            if kind(source) not in SOURCES:
                raise OfficeError("%s cannot become a PDF; it can be made from %s" % (
                    os.path.basename(source), " ".join(SOURCES)))
            text, name, notes = markdown_of(source)
            title = title or name
        if not (text or "").strip():
            raise OfficeError("there is no text to put in the PDF")
        done = pdfwrite.report(out, text, title=title)
        lost = pdfwrite.missing_words(out, text)
        what = "report"
    if done["missing"]:
        notes.append("no font on this machine has these, so they were left out: " + " ".join(done["missing"]))
    if lost:
        notes.append("could not be read back from the PDF, check them: " + ", ".join(lost[:12]))
    return "%s, %d page%s, %d KB" % (what, done["pages"], "" if done["pages"] == 1 else "s",
                                     max(1, done["bytes"] // 1024)), notes
