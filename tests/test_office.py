"""Office documents: Excel, Word, PowerPoint, OpenDocument, PDF.

Every fixture is built here, byte by byte or through ajna's own writers, so
the suite needs nothing installed -- the same promise the code makes. Files
produced by the writers were also opened in Microsoft Word and Excel during
development; that check cannot run in CI and is not pretended here.
"""

import datetime
import hashlib
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, office, tools                          # noqa: E402
from ajna.office import crypto, docx, odf, pdf, pptx, sheets    # noqa: E402
from ajna.tools import files                                     # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def path(self, name):
        return os.path.join(self.dir, name)

    def zip(self, name, parts):
        p = self.path(name)
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as zf:
            for member, data in parts.items():
                zf.writestr(member, data)
        return p


# --- spreadsheets ------------------------------------------------------------

class AddressTest(unittest.TestCase):
    def test_column_letters_round_trip(self):
        for i, letters in ((0, "A"), (25, "Z"), (26, "AA"), (701, "ZZ"), (702, "AAA")):
            self.assertEqual(sheets.col_letter(i), letters)
            self.assertEqual(sheets.col_index(letters), i)

    def test_ranges(self):
        self.assertEqual(sheets.parse_range("B2:D10"), (1, 1, 9, 3))
        self.assertEqual(sheets.parse_range("D10:B2"), (1, 1, 9, 3))
        self.assertEqual(sheets.parse_range("Sheet1!$A$1:$B$2"), (0, 0, 1, 1))
        r0, c0, r1, c1 = sheets.parse_range("C:C")
        self.assertEqual((r0, c0, c1), (0, 2, 2))
        self.assertGreater(r1, 10 ** 6)
        r0, c0, r1, _c1 = sheets.parse_range("3:5")
        self.assertEqual((r0, c0, r1), (2, 0, 4))

    def test_a_bad_reference_says_what_was_expected(self):
        with self.assertRaises(office.OfficeError):
            sheets.split_ref("hello")


XLSX_BY_HAND = {
    "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
    "_rels/.rels": (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'),
    "xl/workbook.xml": (
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Data" sheetId="1" r:id="rId1"/>'
        '<sheet name="Second" sheetId="2" r:id="rId2"/></sheets></workbook>'),
    "xl/_rels/workbook.xml.rels": (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/worksheet" Target="/xl/worksheets/other.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/sharedStrings" Target="sharedStrings.xml"/>'
        '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/styles" Target="styles.xml"/></Relationships>'),
    "xl/sharedStrings.xml": (
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<si><t>Item</t></si><si><r><t>Ri</t></r><r><t>ch</t></r></si>'
        '<si><t>漢字</t><rPh sb="0" eb="1"><t>かんじ</t></rPh></si></sst>'),
    "xl/styles.xml": (
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<numFmts><numFmt numFmtId="170" formatCode="&quot;Day&quot; dd/mm/yyyy"/>'
        '<numFmt numFmtId="171" formatCode="0.00&quot;d&quot;"/></numFmts>'
        '<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="170"/>'
        '<xf numFmtId="171"/><xf numFmtId="20"/></cellXfs></styleSheet>'),
    "xl/worksheets/sheet1.xml": (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>'
        '<c r="C1" t="s"><v>2</v></c></row>'
        '<row r="2"><c r="A2" s="1"><v>45352</v></c><c r="B2" s="2"><v>45353</v></c>'
        '<c r="C2" s="3"><v>2.5</v></c><c r="D2" s="4"><v>0.5</v></c></row>'
        '<row r="4"><c r="A4"><f>SUM(C2:C3)</f><v>2.5</v></c><c r="B4" t="b"><v>1</v></c>'
        '<c r="C4" t="inlineStr"><is><t>inline</t></is></c><c r="D4" t="e"><v>#DIV/0!</v></c>'
        '<c r="E4"><f>A4*2</f></c></row></sheetData></worksheet>'),
    "xl/worksheets/other.xml": (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row><c><v>1</v></c><c><v>2</v></c></row></sheetData></worksheet>'),
}


class XlsxReadTest(Base):
    def setUp(self):
        super().setUp()
        self.book = sheets.Workbook(self.zip("hand.xlsx", XLSX_BY_HAND))
        self.addCleanup(self.book.close)

    def test_sheets_in_workbook_order(self):
        self.assertEqual(self.book.sheet_names, ["Data", "Second"])

    def test_shared_rich_and_phonetic_strings(self):
        g = self.book.grid()
        self.assertEqual(g[(0, 0)], "Item")
        self.assertEqual(g[(0, 1)], "Rich")
        self.assertEqual(g[(0, 2)], "漢字", "the phonetic guide must not be appended")

    def test_dates_come_from_the_style_not_the_number(self):
        g = self.book.grid()
        self.assertEqual(g[(1, 0)], datetime.date(2024, 3, 1))     # built-in format 14
        self.assertEqual(g[(1, 1)], datetime.date(2024, 3, 2))     # custom, quoted literal
        self.assertEqual(g[(1, 2)], 2.5, "a 'd' inside quotes is not a date")
        self.assertEqual(g[(1, 3)], datetime.time(12, 0))          # format 20, h:mm

    def test_other_cell_types(self):
        g = self.book.grid()
        self.assertEqual(g[(3, 0)], 2.5)
        self.assertIs(g[(3, 1)], True)
        self.assertEqual(g[(3, 2)], "inline")
        self.assertEqual(g[(3, 3)], "#DIV/0!")

    def test_formulas_and_a_formula_with_no_saved_value(self):
        f = self.book.formulas()
        self.assertEqual(f[(3, 0)], "=SUM(C2:C3)")
        self.assertEqual(f[(3, 4)], "=A4*2")
        self.assertEqual(self.book.dimensions(), (4, 5),
                         "a formula-only cell still counts toward the used range")
        text = sheets.render_all(self.book.path)
        self.assertIn("`=A4*2`", text)

    def test_cells_without_references_and_absolute_targets(self):
        self.assertEqual(self.book.grid("Second"), {(0, 0): 1, (0, 1): 2})
        self.assertEqual(self.book.resolve_sheet("2"), "Second")
        self.assertEqual(self.book.resolve_sheet("second"), "Second")
        with self.assertRaises(office.OfficeError) as cm:
            self.book.resolve_sheet("Nope")
        self.assertIn("Data, Second", str(cm.exception))

    def test_range_and_table(self):
        r0, c0, rows = self.book.rows("Data", "A1:B2")
        self.assertEqual((r0, c0), (0, 0))
        self.assertEqual(rows, [["Item", "Rich"], [datetime.date(2024, 3, 1), datetime.date(2024, 3, 2)]])
        table = sheets.table(r0, c0, rows)
        self.assertIn("| 2 | 2024-03-01 | 2024-03-02 |", table)

    def test_find(self):
        self.assertEqual(sheets.find(self.book, "inl"), ["Data!C4: inline"])


class XlsxWriteTest(Base):
    def test_round_trip_types(self):
        p = self.path("out.xlsx")
        sheets.write_xlsx(p, [("Data", [
            ["Name", "Qty", "When", "Ok"],
            ["Pen", "3", "2024-01-05", "true"],
            ["Zip", "007", "2024-01-05 10:30", False],
            ["Total", "=SUM(B2:B3)", None, 1.5],
            ["<b>&\"", "  pad  ", "x\u0001y", ""],
        ])])
        book = sheets.Workbook(p)
        self.addCleanup(book.close)
        g = book.grid()
        self.assertEqual(g[(1, 1)], 3)
        self.assertEqual(g[(2, 1)], "007", "leading zeros are an identifier, not a number")
        self.assertEqual(g[(1, 2)], datetime.date(2024, 1, 5))
        self.assertEqual(g[(2, 2)], datetime.datetime(2024, 1, 5, 10, 30))
        self.assertIs(g[(1, 3)], True)
        self.assertEqual(book.formulas()[(3, 1)], "=SUM(B2:B3)")
        self.assertEqual(g[(4, 0)], "<b>&\"")
        self.assertEqual(g[(4, 1)], "  pad  ")
        self.assertEqual(g[(4, 2)], "xy", "a control character would make Excel refuse the file")

    def test_sheet_names_are_made_legal_and_unique(self):
        p = self.path("names.xlsx")
        written = sheets.write_xlsx(p, [("a/b:c", [[1]]), ("A_B_C", [[2]]), ("x" * 40, [[3]])])
        names = [n for n, _ in written]
        self.assertEqual(names[0], "a_b_c")
        self.assertNotEqual(names[0].lower(), names[1].lower())
        self.assertLessEqual(len(names[2]), 31)

    def test_package_parts_are_where_excel_looks(self):
        p = self.path("parts.xlsx")
        sheets.write_xlsx(p, [("S", [[1]])])
        with zipfile.ZipFile(p) as zf:
            self.assertEqual(zf.namelist()[0], "[Content_Types].xml")
            self.assertIn("xl/worksheets/sheet1.xml", zf.namelist())


class CsvTest(Base):
    def test_semicolons_are_sniffed_and_ids_kept(self):
        p = self.path("d.csv")
        with open(p, "w", encoding="utf-8-sig") as fh:
            fh.write("name;zip;n\nA;00123;4.5\nB;9;x\n")
        book = sheets.Workbook(p)
        g = book.grid()
        self.assertEqual(g[(1, 1)], "00123")
        self.assertEqual(g[(1, 2)], 4.5)
        self.assertEqual(g[(0, 0)], "name", "the BOM must not stick to the first cell")

    def test_write_then_read(self):
        p = self.path("o.tsv")
        sheets.write_csv(p, [["a", "b"], [1, None]], "\t")
        self.assertEqual(sheets.Workbook(p).grid(), {(0, 0): "a", (0, 1): "b", (1, 0): 1})


class OdsTest(Base):
    def test_repeated_cells_rows_and_types(self):
        content = (
            '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
            'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
            'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"><office:body>'
            '<office:spreadsheet><table:table table:name="T">'
            '<table:table-row><table:table-cell office:value-type="string"><text:p>a<text:s text:c="2"/>b</text:p>'
            '</table:table-cell><table:table-cell table:number-columns-repeated="2" '
            'office:value-type="float" office:value="7"/></table:table-row>'
            '<table:table-row table:number-rows-repeated="1000000"><table:table-cell '
            'table:number-columns-repeated="16384"/></table:table-row>'
            '<table:table-row><table:table-cell office:value-type="date" office:date-value="2024-02-29"/>'
            '<table:table-cell table:formula="of:=[.B1]*2" office:value-type="float" office:value="14"/>'
            '</table:table-row></table:table></office:spreadsheet></office:body>'
            '</office:document-content>')
        book = sheets.Workbook(self.zip("s.ods", {"mimetype": "application/vnd.oasis.opendocument.spreadsheet",
                                                  "content.xml": content}))
        self.addCleanup(book.close)
        g = book.grid()
        self.assertEqual(g[(0, 0)], "a  b")
        self.assertEqual((g[(0, 1)], g[(0, 2)]), (7, 7))
        # A million empty padding rows advance the row counter without
        # costing a million rows of work.
        self.assertEqual(g[(1000001, 0)], datetime.date(2024, 2, 29))
        self.assertEqual(book.formulas()[(1000001, 1)], "=[.B1]*2")


# --- word ----------------------------------------------------------------------

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def docx_parts(body, styles="", numbering=""):
    rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/styles" Target="styles.xml"/>'
            '<Relationship Id="r2" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/numbering" Target="numbering.xml"/></Relationships>')
    return {
        "_rels/.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/officeDocument" Target="word/document.xml"/></Relationships>'),
        "word/document.xml": '<w:document %s><w:body>%s</w:body></w:document>' % (W, body),
        "word/_rels/document.xml.rels": rels,
        "word/styles.xml": '<w:styles %s>%s</w:styles>' % (W, styles),
        "word/numbering.xml": '<w:numbering %s>%s</w:numbering>' % (W, numbering),
    }


class DocxReadTest(Base):
    def test_localised_heading_style_tracked_changes_and_breaks(self):
        styles = ('<w:style w:styleId="berschrift1"><w:name w:val="heading 1"/></w:style>'
                  '<w:style w:styleId="Custom"><w:name w:val="Custom"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style>')
        body = ('<w:p><w:pPr><w:pStyle w:val="berschrift1"/></w:pPr><w:r><w:t>Titel</w:t></w:r></w:p>'
                '<w:p><w:pPr><w:pStyle w:val="Custom"/></w:pPr><w:r><w:t>Sub</w:t></w:r></w:p>'
                '<w:p><w:r><w:t xml:space="preserve">keep </w:t></w:r>'
                '<w:del><w:r><w:delText>gone</w:delText></w:r></w:del>'
                '<w:ins><w:r><w:t>new</w:t></w:r></w:ins><w:r><w:tab/><w:t>a</w:t><w:br/><w:t>b</w:t></w:r></w:p>')
        text = docx.read(self.zip("a.docx", docx_parts(body, styles)))
        self.assertIn("# Titel", text)
        self.assertIn("## Sub", text)
        self.assertIn("keep new\ta\nb", text)
        self.assertNotIn("gone", text)

    def test_numbering_from_the_paragraph_and_from_the_style(self):
        numbering = ('<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/></w:lvl>'
                     '<w:lvl w:ilvl="1"><w:numFmt w:val="lowerLetter"/></w:lvl></w:abstractNum>'
                     '<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl></w:abstractNum>'
                     '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
                     '<w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>')
        styles = ('<w:style w:styleId="ListBullet"><w:name w:val="List Bullet"/><w:pPr><w:numPr>'
                  '<w:numId w:val="2"/></w:numPr></w:pPr></w:style>'
                  '<w:style w:styleId="ListBullet2"><w:name w:val="List Bullet 2"/>'
                  '<w:basedOn w:val="ListBullet"/></w:style>')

        def item(text, num, lvl=0):
            return ('<w:p><w:pPr><w:numPr><w:ilvl w:val="%d"/><w:numId w:val="%d"/></w:numPr></w:pPr>'
                    '<w:r><w:t>%s</w:t></w:r></w:p>' % (lvl, num, text))
        body = (item("one", 1) + item("sub", 1, 1) + item("sub2", 1, 1) + item("two", 1)
                + item("again", 1, 1)
                + '<w:p><w:pPr><w:pStyle w:val="ListBullet"/></w:pPr><w:r><w:t>dot</w:t></w:r></w:p>'
                + '<w:p><w:pPr><w:pStyle w:val="ListBullet2"/></w:pPr><w:r><w:t>inherited</w:t></w:r></w:p>')
        text = docx.read(self.zip("l.docx", docx_parts(body, styles, numbering)))
        self.assertIn("1. one\n  a. sub\n  b. sub2\n2. two\n  a. again\n- dot\n- inherited", text)

    def test_tables_with_pipes_and_content_controls(self):
        body = ('<w:sdt><w:sdtContent><w:tbl><w:tr><w:tc><w:p><w:r><w:t>k|1</w:t></w:r></w:p></w:tc>'
                '<w:tc><w:p><w:r><w:t>v</w:t></w:r></w:p><w:p><w:r><w:t>w</w:t></w:r></w:p></w:tc></w:tr>'
                '<w:tr><w:tc><w:p/></w:tc></w:tr></w:tbl></w:sdtContent></w:sdt>')
        text = docx.read(self.zip("t.docx", docx_parts(body)))
        self.assertIn("| k\\|1 | v / w |\n|---|---|\n|  |  |", text)


class DocxWriteTest(Base):
    MD = ("# Report\n\nSome **bold**, *italic*, `code` and a_snake_name\ncontinued.\n\n"
          "- a\n- b\n  - nested\n1. first\n2. second\n\n"
          "| Name | Qty |\n|:---|---:|\n| Pen | 3 |\n| a\\|b | 1 |\n\n"
          "> quoted\n\n```\nx = 1\n\n  y\n```\n\n---\n\n## End")

    def test_round_trip(self):
        p = self.path("w.docx")
        stats = docx.write(p, self.MD, title="Title")
        self.assertEqual(stats["tables"], 1)
        self.assertEqual(stats["lists"], 2)
        text = docx.read(p)
        self.assertTrue(text.startswith("# Title\n\n# Report"))
        self.assertIn("Some bold, italic, code and a_snake_name continued.", text)
        self.assertIn("- a\n- b\n  - nested\n1. first\n2. second", text)
        self.assertIn("| Name | Qty |\n|---|---|\n| Pen | 3 |\n| a\\|b | 1 |", text)
        self.assertIn("quoted", text)
        self.assertIn("x = 1", text)
        self.assertIn("## End", text)

    def test_numbered_lists_restart(self):
        p = self.path("n.docx")
        docx.write(p, "1. a\n2. b\n\npara\n\n1. c\n")
        self.assertIn("1. c", docx.read(p))

    def test_the_package_is_well_formed(self):
        p = self.path("x.docx")
        docx.write(p, "| only | header |\n\ntext <&> \u0007bell")
        from ajna.office.package import parse_xml
        with zipfile.ZipFile(p) as zf:
            for name in zf.namelist():
                if name.endswith(".xml") or name.endswith(".rels"):
                    parse_xml(zf.read(name), name)        # raises if malformed
            self.assertIn(b"<w:tblGrid>", zf.read("word/document.xml"))


# --- powerpoint and opendocument ------------------------------------------------

P = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
     'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
     'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')


def slide(shapes, hidden=False):
    return '<p:sld %s%s><p:cSld><p:spTree>%s</p:spTree></p:cSld></p:sld>' % (
        P, ' show="0"' if hidden else "", shapes)


def shape(text, y, title=False, lvl=0):
    ph = '<p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>' if title else ""
    return ('<p:sp>%s<p:spPr><a:xfrm><a:off x="0" y="%d"/></a:xfrm></p:spPr><p:txBody>'
            '<a:p><a:pPr lvl="%d"/><a:r><a:t>%s</a:t></a:r></a:p></p:txBody></p:sp>' % (ph, y, lvl, text))


class PptxTest(Base):
    def make(self):
        rel = ('<Relationship Id="%s" Type="http://schemas.openxmlformats.org/officeDocument/'
               '2006/relationships/%s" Target="%s"/>')
        return self.zip("d.pptx", {
            "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                           + rel % ("r", "officeDocument", "ppt/presentation.xml") + '</Relationships>',
            "ppt/presentation.xml": '<p:presentation %s><p:sldIdLst><p:sldId id="256" r:id="rB"/>'
                                    '<p:sldId id="257" r:id="rA"/></p:sldIdLst></p:presentation>' % P,
            "ppt/_rels/presentation.xml.rels":
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                + rel % ("rA", "slide", "slides/slide1.xml") + rel % ("rB", "slide", "slides/slide2.xml")
                + '</Relationships>',
            # slide2.xml is shown first: order comes from sldIdLst.
            "ppt/slides/slide2.xml": slide(shape("lower", 500) + shape("upper", 100)
                                           + shape("Agenda", 900, title=True) + shape("deep", 600, lvl=1)),
            "ppt/slides/slide1.xml": slide(shape("Second", 0, title=True), hidden=True),
            "ppt/slides/_rels/slide1.xml.rels":
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                + rel % ("n", "notesSlide", "../notesSlides/notesSlide1.xml") + '</Relationships>',
            "ppt/notesSlides/notesSlide1.xml": slide(shape("2", 0) + shape("say hi", 10)),
        })

    def test_order_reading_order_title_notes(self):
        p = self.make()
        text = pptx.read(p)
        first, second = text.split("--- slide 2")
        self.assertIn("# Agenda\nupper\nlower\n  deep", first)
        self.assertIn("(hidden)", second)
        self.assertIn("# Second", second)
        self.assertIn("Notes: say hi", second)
        self.assertNotIn("Notes: 2", second)
        self.assertEqual(pptx.slide_count(p), 2)

    def test_pages_selects_slides(self):
        text = pptx.read(self.make(), pages={2})
        self.assertNotIn("Agenda", text)
        self.assertIn("Second", text)


class OdtTest(Base):
    def test_headings_lists_tables(self):
        content = (
            '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
            'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
            'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"><office:body><office:text>'
            '<text:h text:outline-level="2">Head</text:h><text:p>a<text:tab/>b<text:line-break/>c</text:p>'
            '<text:list><text:list-item><text:p>one</text:p><text:list><text:list-item><text:p>inner'
            '</text:p></text:list-item></text:list></text:list-item></text:list>'
            '<table:table><table:table-row><table:table-cell><text:p>x</text:p></table:table-cell>'
            '<table:table-cell><text:p>y</text:p></table:table-cell></table:table-row></table:table>'
            '</office:text></office:body></office:document-content>')
        text = odf.read_text(self.zip("d.odt", {"content.xml": content}))
        self.assertIn("## Head\na\tb\nc", text)
        self.assertIn("- one\n  - inner", text)
        self.assertIn("| x | y |", text)


# --- pdf ---------------------------------------------------------------------------

def build_pdf(objects, trailer=b"", header=b"%PDF-1.7\n"):
    """objects: list of bodies; object N is objects[N-1]."""
    out = bytearray(header)
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R %s >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, trailer, xref)
    return bytes(out)


def stream(data, extra=b"", compress=True):
    if compress:
        data = zlib.compress(data)
        extra += b" /Filter /FlateDecode"
    return b"<< /Length %d%s >>\nstream\n" % (len(data), extra) + data + b"\nendstream"


def simple_doc(content, font=b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
                             b"/Encoding /WinAnsiEncoding >>", extra=()):
    return [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>",
            stream(content), font] + list(extra)


class PdfTextTest(Base):
    def write(self, data, name="a.pdf"):
        p = self.path(name)
        with open(p, "wb") as fh:
            fh.write(data)
        return p

    def test_lines_in_reading_order_kerning_and_spaces(self):
        content = (b"BT /F1 12 Tf 72 680 Td [(Ker) -50 (ning) -600 (gap)] TJ ET\n"
                   b"BT /F1 12 Tf 72 700 Td (Hello \\(World\\)) Tj ET\n"
                   b"BT /F1 12 Tf 300 700 Td (right) Tj ET\n"
                   b"BT /F1 12 Tf 72 600 Td (\\223quoted\\224 \\226 dash) Tj ET")
        text = pdf.read(self.write(build_pdf(simple_doc(content))))
        lines = text.splitlines()
        self.assertEqual(lines[0], "--- page 1 of 1 ---")
        self.assertTrue(lines[1].startswith("Hello (World)"))
        self.assertTrue(lines[1].endswith("right"))
        self.assertEqual(lines[2], "Kerning gap", "small kerns join, a wide one is a space")
        self.assertEqual(lines[3], "", "a big vertical gap is a paragraph break")
        self.assertEqual(lines[4], "“quoted” – dash")

    def test_double_letters_drawn_one_glyph_at_a_time_survive(self):
        # "skill" as five runs, the two l's a narrow glyph apart; and a word
        # painted twice 0.4pt apart (fake bold), which must appear once.
        content = (b"BT /F1 12 Tf 10 100 Td (s) Tj 6 0 Td (k) Tj 6 0 Td (i) Tj "
                   b"2.66 0 Td (l) Tj 2.66 0 Td (l) Tj ET "
                   b"BT /F1 12 Tf 10 50 Td (Bold) Tj ET BT /F1 12 Tf 10.4 50 Td (Bold) Tj ET")
        text = pdf.read(self.write(build_pdf(simple_doc(content))))
        self.assertIn("skill", text)
        self.assertIn("Bold", text)
        self.assertNotIn("BoldBold", text)
        self.assertNotIn("Bold Bold", text)

    def test_type0_font_with_tounicode_hindi(self):
        cmap = (b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
                b"1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
                b"2 beginbfchar <0001> <0928> <0005> <092E0947> endbfchar\n"
                b"1 beginbfrange <0002> <0004> <0041> endbfrange\n"
                b"1 beginbfrange <0010> <0011> [<0078> <0079>] endbfrange\n"
                b"endcmap CMapName currentdict /CMap defineresource pop end end")
        font = (b"<< /Type /Font /Subtype /Type0 /BaseFont /X /Encoding /Identity-H "
                b"/DescendantFonts [6 0 R] /ToUnicode 7 0 R >>")
        extra = [b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /X /DW 500 /W [1 [600] 2 4 500] >>",
                 stream(cmap)]
        content = b"BT /F1 10 Tf 50 50 Td <00010005000200030004> Tj <00100011> Tj ET"
        text = pdf.read(self.write(build_pdf(simple_doc(content, font, extra))))
        self.assertIn("नमेABCxy", text)

    def test_differences_and_glyph_names(self):
        font = (b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman /Encoding "
                b"<< /Type /Encoding /Differences [65 /eacute /fi /uni0915 /a.sc /f_f] >> >>")
        text = pdf.read(self.write(build_pdf(simple_doc(b"BT /F1 12 Tf 10 10 Td (ABCDE) Tj ET", font))))
        self.assertIn("éfiकaff", text, "ligatures come out as plain letters")

    def test_form_xobjects_and_inline_images(self):
        form = stream(b"BT /F1 12 Tf 0 0 Td (inside form) Tj ET",
                      b" /Type /XObject /Subtype /Form /BBox [0 0 100 100] "
                      b"/Resources << /Font << /F1 5 0 R >> >>")
        page = b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> /XObject << /Fm 6 0 R >> >> >>"
        content = (b"BI /W 2 /H 1 /BPC 8 /CS /G ID \x00(EI) EI\n"
                   b"q 1 0 0 1 100 500 cm /Fm Do Q BT /F1 12 Tf 100 700 Td (top) Tj ET")
        objs = simple_doc(content, extra=[form])
        objs[2] = page
        text = pdf.read(self.write(build_pdf(objs)))
        self.assertIn("top\n\ninside form", text)

    def test_pages_selection_and_scanned_page_note(self):
        objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >>",
                b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
                stream(b"BT /F1 12 Tf 10 10 Td (first) Tj ET"),
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                b"<< /Type /Page /Parent 2 0 R /Contents 7 0 R /Resources << /XObject << /Im 8 0 R >> >> >>",
                stream(b"q 100 0 0 100 0 0 cm /Im Do Q"),
                stream(b"\xff\xd8", b" /Type /XObject /Subtype /Image /Width 1 /Height 1", compress=False)]
        p = self.write(build_pdf(objs))
        only_two = pdf.read(p, pages={2})
        self.assertNotIn("first", only_two)
        self.assertIn("page 2 of 2", only_two)
        self.assertIn("image", only_two)
        self.assertIn("(no pages in that range", pdf.read(p, pages={9}))

    def test_object_streams_and_a_broken_xref(self):
        inner = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"]
        header, body, pos = b"", b"", 0
        for num, obj in zip((1, 2), inner):
            header += b"%d %d " % (num, pos)
            body += obj + b" "
            pos += len(obj) + 1
        objstm = stream(header + body, b" /Type /ObjStm /N 2 /First %d" % len(header))
        objs = [b"null", b"null",
                b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
                stream(b"BT /F1 12 Tf 10 10 Td (from objstm) Tj ET"),
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>", objstm]
        data = build_pdf(objs)
        # Remove "1 0 obj null" and "2 0 obj null" so only the stream defines them,
        # and wreck the xref offsets.
        data = data.replace(b"1 0 obj\nnull\nendobj\n", b"").replace(b"2 0 obj\nnull\nendobj\n", b"")
        data = data.replace(b" 00000 n ", b" 00000 x ")
        self.assertIn("from objstm", pdf.read(self.write(data)))

    def test_filters(self):
        import base64
        for sample in (b"Hello World", b"\x00\x00\x00\x00tail", b"x"):
            self.assertEqual(pdf._a85(b"<~" + base64.a85encode(sample) + b"~>"), sample)
        self.assertEqual(pdf._ahx(b"48 65 6C6C6F>"), b"Hello")
        self.assertEqual(pdf._rle(bytes([2]) + b"abc" + bytes([254]) + b"z" + bytes([128])), b"abczzz")
        # LZW of "-----A---B" from the PDF specification's example.
        self.assertEqual(pdf._lzw(bytes.fromhex("800B6050220C0C8501")), b"-----A---B")
        # PNG "Up" predictor, two rows of three bytes.
        self.assertEqual(pdf._predict(bytes([2, 1, 2, 3, 2, 1, 1, 1]),
                                      {"Predictor": 12, "Columns": 3}), bytes([1, 2, 3, 2, 3, 4]))

    def test_glyph_tables_are_complete(self):
        self.assertEqual(len(pdf._ASCII_NAMES), 95)
        self.assertEqual(len(pdf._LATIN1_NAMES), 96)
        self.assertEqual(pdf.glyph_to_text("eacute"), "é")
        self.assertEqual(pdf.glyph_to_text("asciitilde"), "~")

    def test_not_a_pdf_and_info(self):
        with self.assertRaises(office.OfficeError):
            pdf.read(self.write(b"hello", "x.pdf"))
        objs = simple_doc(b"BT /F1 12 Tf 10 10 Td (x) Tj ET", extra=[b"<< /Title <FEFF0915> /Author (Me) >>"])
        meta = pdf.info(self.write(build_pdf(objs, trailer=b"/Info 6 0 R")))
        self.assertEqual(meta["Title"], "क")
        self.assertEqual(meta["Pages"], "1")


# --- encryption ------------------------------------------------------------------

class AesTest(unittest.TestCase):
    def test_fips_197_vectors(self):
        pt = bytes.fromhex("00112233445566778899aabbccddeeff")
        for key, ct in ((bytes(range(16)), "69c4e0d86a7b0430d8cdb78070b4c55a"),
                        (bytes(range(24)), "dda97ca4864cdfe06eaf70a0ec0d7191"),
                        (bytes(range(32)), "8ea2b7ca516745bfeafc49904b496089")):
            self.assertEqual(crypto.aes_encrypt_block(key, pt).hex(), ct)
            self.assertEqual(crypto.aes_decrypt_block(key, bytes.fromhex(ct)), pt)

    def test_cbc_round_trip_and_padding(self):
        key, iv = os.urandom(16), os.urandom(16)
        data = b"seventeen bytes!!"
        padded = data + bytes([15]) * 15
        ct = crypto.aes_cbc_encrypt(key, iv, padded)
        self.assertEqual(crypto.aes_cbc_decrypt(key, iv + ct), data)

    def test_rc4(self):
        self.assertEqual(crypto.rc4(b"Key", b"Plaintext").hex(), "bbf316e8d940af0ad3")


def _xor(key, i):
    return bytes(b ^ i for b in key)


def encrypted_pdf(method, user_password=b""):
    """A one-page PDF encrypted the way Acrobat does it, R3 RC4 or R4 AESV2."""
    file_id = bytes.fromhex("0123456789abcdef0123456789abcdef")
    r = 3 if method == "RC4" else 4
    # Algorithm 3: the owner entry.
    k = hashlib.md5((b"owner" + crypto.PAD)[:32]).digest()
    for _ in range(50):
        k = hashlib.md5(k).digest()
    o = crypto.rc4(k[:16], (user_password + crypto.PAD)[:32])
    for i in range(1, 20):
        o = crypto.rc4(_xor(k[:16], i), o)
    p = -4
    # Algorithm 2: the file key.
    h = hashlib.md5((user_password + crypto.PAD)[:32] + o + (p & 0xFFFFFFFF).to_bytes(4, "little") + file_id)
    key = h.digest()
    for _ in range(50):
        key = hashlib.md5(key[:16]).digest()
    key = key[:16]
    # Algorithm 5: the user entry.
    u = crypto.rc4(key, hashlib.md5(crypto.PAD + file_id).digest())
    for i in range(1, 20):
        u = crypto.rc4(_xor(key, i), u)
    u += b"\x00" * 16

    def seal(num, data):
        if method == "RC4":
            okey = hashlib.md5(key + num.to_bytes(3, "little") + b"\x00\x00").digest()[:16]
            return crypto.rc4(okey, data)
        okey = hashlib.md5(key + num.to_bytes(3, "little") + b"\x00\x00sAlT").digest()[:16]
        pad = 16 - len(data) % 16
        iv = b"\x11" * 16
        return iv + crypto.aes_cbc_encrypt(okey, iv, data + bytes([pad]) * pad)

    content = zlib.compress(b"BT /F1 12 Tf 10 10 Td (secret text) Tj ET")
    sealed = seal(4, content)
    title = seal(6, b"Locked title")
    if method == "RC4":
        enc = b"<< /Filter /Standard /V 2 /R 3 /Length 128 /P -4 /O <%s> /U <%s> >>" % (
            o.hex().encode(), u.hex().encode())
    else:
        enc = (b"<< /Filter /Standard /V 4 /R 4 /Length 128 /P -4 /O <%s> /U <%s> "
               b"/CF << /StdCF << /CFM /AESV2 /Length 16 /AuthEvent /DocOpen >> >> "
               b"/StmF /StdCF /StrF /StdCF >>" % (o.hex().encode(), u.hex().encode()))
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(sealed) + sealed + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Title <%s> >>" % title.hex().encode(),
            enc]
    return build_pdf(objs, trailer=b"/Info 6 0 R /Encrypt 7 0 R /ID [<%s> <%s>]" % (
        file_id.hex().encode(), file_id.hex().encode()))


class EncryptedPdfTest(Base):
    def open(self, data):
        p = self.path("e.pdf")
        with open(p, "wb") as fh:
            fh.write(data)
        return p

    def test_rc4_with_no_open_password(self):
        p = self.open(encrypted_pdf("RC4"))
        self.assertIn("secret text", pdf.read(p))
        meta = pdf.info(p)
        self.assertEqual(meta["Title"], "Locked title")
        self.assertIn("Encrypted", meta)

    def test_aes_with_no_open_password(self):
        p = self.open(encrypted_pdf("AES"))
        self.assertIn("secret text", pdf.read(p))
        self.assertEqual(pdf.info(p)["Title"], "Locked title")

    def test_a_real_password_is_reported_not_garbled(self):
        p = self.open(encrypted_pdf("AES", user_password=b"hunter2"))
        with self.assertRaises(office.OfficeError) as cm:
            pdf.read(p)
        self.assertIn("password", str(cm.exception))


# --- safety and dispatch ------------------------------------------------------------

class SafetyTest(Base):
    def test_doctype_is_refused(self):
        bomb = ('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]>'
                '<w:document %s><w:body/></w:document>' % W)
        parts = docx_parts("")
        parts["word/document.xml"] = bomb
        with self.assertRaises(office.OfficeError):
            docx.read(self.zip("b.docx", parts))

    def test_not_a_zip(self):
        p = self.path("fake.xlsx")
        with open(p, "w") as fh:
            fh.write("name,qty\n")
        with self.assertRaises(office.OfficeError) as cm:
            office.extract(p)
        self.assertIn("zip", str(cm.exception))

    def test_legacy_formats_say_what_to_do(self):
        for ext in (".xls", ".doc", ".ppt"):
            with self.assertRaises(office.OfficeError) as cm:
                office.extract(self.path("old" + ext))
            self.assertIn("Save it as", str(cm.exception))

    def test_page_specs(self):
        self.assertEqual(office.parse_pages("1-3,7"), {1, 2, 3, 7})
        self.assertEqual(office.parse_pages("5-3"), {3, 4, 5})
        self.assertIsNone(office.parse_pages(""))
        self.assertIsNone(office.parse_pages("all"))
        self.assertEqual(office.parse_pages(4), {4})


class ToolTest(Base):
    def setUp(self):
        super().setUp()
        tools.load()
        self.asked = []
        self.ctx = tools.Context(self.dir, config.load(),
                                 permit=lambda *a, **k: self.asked.append(a) or True)

    def call(self, name, **args):
        return tools.REGISTRY[name].fn(self.ctx, **args)

    def test_read_extracts_documents_and_write_refuses_them(self):
        docx.write(self.path("r.docx"), "# Hello\n\nworld")
        result = files.read(self.ctx, "r.docx")
        self.assertFalse(result.error)
        self.assertIn("# Hello", result.content)
        result = files.write(self.ctx, "r.docx", "plain text")
        self.assertTrue(result.error)
        self.assertIn("would destroy it", result.content)
        self.assertIn("# Hello", docx.read(self.path("r.docx")), "the file is untouched")

    def test_sheet_write_list_read_find(self):
        result = self.call("sheet", path="out/s.xlsx", action="write",
                           rows=[{"item": "pen", "qty": "2"}, {"item": "ink", "qty": 5}])
        self.assertFalse(result.error, result.content)
        self.assertEqual(self.asked[0][0], "write", "writing asks permission")
        self.assertIn("3 rows x 2 columns", self.call("sheet", path="out/s.xlsx", action="list").content)
        self.assertIn("| 3 | ink | 5 |", self.call("sheet", path="out/s.xlsx").content)
        self.assertIn("A3: ink", self.call("sheet", path="out/s.xlsx", action="find", query="INK").content)

    def test_sheet_write_several_sheets_and_bad_targets(self):
        result = self.call("sheet", path="m.xlsx", action="write",
                           sheets={"A": [[1]], "B": '[["x"], [2]]'})
        self.assertFalse(result.error, result.content)
        self.assertIn("B (2 rows)", result.content)
        self.assertTrue(self.call("sheet", path="m.csv", action="write",
                                  sheets={"A": [[1]], "B": [[2]]}).error)
        self.assertTrue(self.call("sheet", path="m.docx", action="write", rows=[[1]]).error)

    def test_declined_write_leaves_nothing(self):
        self.ctx.permit = lambda *a, **k: False
        result = self.call("doc", path="no.docx", action="write", content="# x")
        self.assertTrue(result.error)
        self.assertFalse(os.path.exists(self.path("no.docx")))

    def test_doc_write_read_find_info(self):
        result = self.call("doc", path="d.docx", action="write",
                           content="# Plan\n\n- ship it\n- tell people", title="Notes")
        self.assertFalse(result.error, result.content)
        self.assertIn("# Notes; # Plan", result.content)
        self.assertIn("- tell people", self.call("doc", path="d.docx").content)
        self.assertIn("ship it", self.call("doc", path="d.docx", action="find", query="SHIP").content)
        self.assertIn("Words:", self.call("doc", path="d.docx", action="info").content)
        self.assertFalse(self.call("doc", path="d.pdf", action="write", content="x").error)

    def test_a_missing_action_is_inferred(self):
        result = self.call("sheet", path="i.xlsx", rows=[["a"], [1]])
        self.assertIn("Wrote i.xlsx", result.content)
        self.assertIn("A2: 1", self.call("sheet", path="i.xlsx", query="1").content)
        result = self.call("doc", path="i.docx", content="# T")
        self.assertIn("Wrote i.docx", result.content)

    def test_invented_tool_names_reach_these_tools(self):
        from ajna import repair
        for wrong, right in (("read_pdf", "read"), ("write_excel", "sheet"),
                             ("create_docx", "doc"), ("security_audit", "audit")):
            self.assertEqual(repair.TOOL_ALIASES.get(wrong), right)

    def test_doc_reads_pdf_pages(self):
        with open(self.path("p.pdf"), "wb") as fh:
            fh.write(build_pdf(simple_doc(b"BT /F1 12 Tf 10 10 Td (pdf words) Tj ET")))
        self.assertIn("pdf words", self.call("doc", path="p.pdf", pages="1").content)
        self.assertIn("Pages: 1", self.call("doc", path="p.pdf", action="info").content)
        self.assertIn("page 1: pdf words",
                      self.call("doc", path="p.pdf", action="find", query="words").content)


if __name__ == "__main__":
    unittest.main()
