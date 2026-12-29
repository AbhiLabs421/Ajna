"""PDFs ajna writes: the words survive, the sums are right, nothing is clobbered."""

import contextlib
import copy
import io
import json
import os
import random
import re
import shutil
import sys
import tempfile
import unittest
from decimal import Decimal
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ajna import cli, config, tools, ui                                # noqa: E402
from ajna.office import OfficeError, docx, invoice, pdf, pdfwrite, sheets, topdf   # noqa: E402

BASE = {"from": {"name": "Kestrel Works"}, "to": "Harbour Estates", "number": "7", "date": "1 May 2026"}


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.out = os.path.join(self.dir, "out.pdf")

    def path(self, name, text=None):
        path = os.path.join(self.dir, name)
        if text is not None:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        return path

    def read(self, path=None):
        return " ".join(pdf.read(path or self.out).split())

    def bill(self, items, **more):
        return invoice.work_out({**BASE, "items": items, **more})


class ReportTest(Case):
    def test_words_survive(self):
        text = ("# Title here\n\nPlain **bold** *leaning* `code_x` and [a link](https://example.com/a).\n\n"
                "- one\n  - nested item\n3. third\n\n> quoted words\n\n```\nx = (1)\\2\n```\n\n"
                "| Name | Cost |\n|---|---|\n| Pump \\| marine | 24,800 |\n\nCaf\u00e9 \u201cquoted\u201d \u20ac5 5*3*2 a_b_c")
        done = pdfwrite.report(self.out, text)
        self.assertEqual(pdfwrite.missing_words(self.out, text), [])
        back = self.read()
        for part in ("Title here", "bold leaning code_x and a link", "3. third", "x = (1)\\2", "Pump | marine",
                     "\u20ac5", "5*3*2 a_b_c", "Page 1 of 1"):
            self.assertIn(part, back)
        self.assertEqual((done["pages"], done["missing"]), (1, {}))

    def test_missing_word_is_noticed(self):
        pdfwrite.report(self.out, "The boiler is new.")
        self.assertEqual(pdfwrite.missing_words(self.out, "The boiler is ancient."), ["ancient"])

    def test_long_table_repeats_its_header(self):
        rows = "\n".join("| Row%d | %d |" % (i, i) for i in range(150))
        pdfwrite.report(self.out, "| Label | Count |\n|---|---|\n" + rows)
        pages = pdf.page_texts(pdf.Document(self.out))[0]
        self.assertGreater(len(pages), 2)
        self.assertTrue(all("Label" in t for _n, t, _ in pages))
        text = self.read()
        self.assertEqual(sorted(map(int, re.findall(r"Row(\d+)", text))), list(range(150)))

    def test_awkward_content_ends(self):
        for text in ("x" * 5000, "| " + " | ".join("wide%d" % i for i in range(30)) + " |",
                     "| a | b |\n|---|---|\n| " + "word " * 3000 + "| z |", "#\n\n-\n\n>\n", "| |\n|---|",
                     "****\n__ __ ``\n[]( )\n![x]()", "\x00\x07 bell \u200b"):
            done = pdfwrite.report(self.out, text + "\n\nend.")
            self.assertLess(done["pages"], 40)
            self.assertIn("end.", self.read())

    def test_nothing_is_drawn_off_the_page(self):
        text = "# " + "Long title " * 12 + "\n\n" + "word " * 900 + "\n\n" + "1. " + "Q" * 300
        seen = []
        real = pdfwrite.Canvas.text

        def spy(canvas, x, y, words, style="", size=10, color="", **kw):
            seen.append((x, x + canvas.fonts.width(words, style, size), y))
            return real(canvas, x, y, words, style, size, color or pdfwrite.INK, **kw)
        with mock.patch.object(pdfwrite.Canvas, "text", spy):
            pdfwrite.report(self.out, text)
        self.assertTrue(all(0 < a and b <= pdfwrite.PAGE[0] - pdfwrite.MARGIN + 1 and 0 < y < pdfwrite.PAGE[1]
                            for a, b, y in seen))

    def test_scripts_that_need_shaping_are_refused(self):
        for text in ("\u0928\u092e\u0938\u094d\u0924\u0947", "\u0645\u0631\u062d\u0628\u0627"):
            with self.assertRaisesRegex(OfficeError, "docx"):
                pdfwrite.report(self.out, text)
        self.assertFalse(os.path.exists(self.out))

    def test_characters_no_font_has_are_reported(self):
        with mock.patch.object(pdfwrite, "_FOUND", {}):
            done = pdfwrite.report(self.out, "Done \U0001f389 today")
        self.assertEqual(done["missing"], {"\U0001f389": 1})
        self.assertIn("Done", self.read())

    @unittest.skipUnless(any(n in pdfwrite._font_files() for n in ("arial.ttf", "DejaVuSans.ttf", "Arial.ttf")),
                         "no system font")
    def test_embedded_font_reads_back(self):
        pdfwrite.report(self.out, "Cost \u20b9500 and \u0416\u0443\u043a \u017b\u00f3\u0142w")
        self.assertIn("\u20b9500 and \u0416\u0443\u043a \u017b\u00f3\u0142w", self.read())

    def test_links_are_only_web_links(self):
        pdfwrite.report(self.out, "[a](javascript:alert(1)) [b](file:///etc/passwd) [c](https://ok.example/x)")
        with open(self.out, "rb") as fh:
            raw = fh.read()
        self.assertEqual(re.findall(rb"/URI \(([^)]*)\)", raw), [b"https://ok.example/x"])


class InvoiceTest(Case):
    def test_sums(self):
        inv = self.bill([{"description": "a", "qty": 3, "rate": "33.335", "tax": 18},
                         {"description": "b", "qty": 1, "rate": 100, "tax": 5}], discount="10%",
                        tax_split=["CGST", "SGST"])
        rows = dict(inv["rows"])
        self.assertEqual(rows["Subtotal"], Decimal("200.01"))
        self.assertEqual(rows["Discount (10%)"], Decimal("-20.00"))
        self.assertEqual(rows["CGST 9% on 90.01"], Decimal("8.10"))
        self.assertEqual(rows["SGST 2.5% on 90.00"], Decimal("2.25"))
        self.assertEqual(inv["total"], Decimal("200.71"))

    def test_rows_always_add_up(self):
        rng = random.Random(3)
        for _ in range(300):
            items = [{"name": "i", "qty": str(rng.randint(1, 900) / 10), "rate": str(rng.randint(1, 99999) / 100),
                      "tax": rng.choice([0, 5, 12, 18, 28])} for _ in range(rng.randint(1, 7))]
            inv = self.bill(items, discount="%d%%" % rng.randint(0, 40), tax_split=rng.choice([[], ["C", "S"]]))
            rows = [(k, v) for k, v in inv["rows"] if k != "Taxable amount"]
            self.assertEqual(sum(v for _k, v in rows), inv["total"])

    def test_a_wrong_total_writes_nothing(self):
        for more in ({"total": 119}, {"items": [{"name": "a", "qty": 2, "rate": 50, "amount": 90}]}):
            with self.assertRaisesRegex(OfficeError, "Nothing was written"):
                invoice.write(self.out, {**BASE, "items": [{"name": "a", "rate": 100, "tax": 18}], **more})
        self.assertFalse(os.path.exists(self.out))
        invoice.write(self.out, {**BASE, "items": [{"name": "a", "rate": 100, "tax": 18}], "total": "118.00"})

    def test_reading_amounts(self):
        for given, want in (("Rs. 500", "500"), ("\u20b91,50,000.50", "150000.50"), ("$ 1,234", "1234"),
                            ("-20", "-20"), (0.1, "0.1"), ("500 INR", "500"), ("1234567", "1234567")):
            self.assertEqual(invoice._money(given, "x"), Decimal(want), given)
        for bad in ("1,5", "1.234,50", "12 or 13", "", None, True, "abc", "5-6", float("nan")):
            with self.assertRaises(OfficeError, msg=repr(bad)):
                invoice._money(bad, "x")

    def test_what_is_missing_is_said_not_invented(self):
        inv = invoice.work_out({"from": "A", "to": "B", "items": [{"name": "x", "rate": 1}], "colour": "red"})
        self.assertEqual(inv["number"], "")
        self.assertEqual(len(inv["warnings"]), 3)
        for bad in ({}, {"from": "A", "to": "B", "items": []}, {"from": "A", "items": [{"name": "x", "rate": 1}]},
                    {"from": "A", "to": "B", "items": [{"name": "x"}]}, [], "{broken"):
            with self.assertRaises(OfficeError):
                invoice.work_out(bad)

    def test_words_and_grouping(self):
        self.assertEqual(invoice.grouped(Decimal("12345678.5"), 2, True), "1,23,45,678.50")
        self.assertEqual(invoice.grouped(Decimal("-1234567"), 0, False), "-1,234,567")
        self.assertEqual(invoice.in_words(10250000, True), "one crore two lakh fifty thousand")
        self.assertEqual(self.bill([{"name": "x", "rate": "1.05"}])["words"], "One rupee and five paise only")

    def test_page(self):
        data = copy.deepcopy(invoice.SAMPLE)
        data["items"] *= 25
        data["items"][0] = {"description": "Bolt *M8* <b> a_b_c | x", "rate": 2}
        done = invoice.write(self.out, data)
        text = self.read()
        self.assertGreater(done["pages"], 1)
        for part in ("Tax invoice", "INV-001", "Your Company", "Customer Name", "Bolt *M8* <b> a_b_c | x",
                     done["total"].lstrip("\u20b9Rs. "), "Amount in words"):
            self.assertIn(part, text)


class ConvertTest(Case):
    def test_sources(self):
        docx.write(self.path("a.docx"), "# Lease\n\nThe rent is 500.", title="Lease of 14 Quay Street")
        sheets.write_xlsx(self.path("b.xlsx"), [("One", [["City", "Sum"], ["Pune|x", 12]]), ("Two", [["K"], ["v9"]])])
        self.path("c.txt", "first line\nsecond *line*\n# not a heading")
        self.path("d.html", "<h1>Fees</h1><p>Joining costs 40.</p>")
        for name, want in (("a.docx", "The rent is 500."), ("b.xlsx", "Pune|x"), ("b.xlsx", "v9"),
                           ("c.txt", "second *line* # not a heading"), ("d.html", "Joining costs 40.")):
            _summary, notes = topdf.make(self.out, source=self.path(name))
            self.assertIn(want, self.read(), name)
            self.assertFalse([n for n in notes if "read back" in n], name)
        with self.assertRaises(OfficeError):
            topdf.make(self.out, source=self.path("e.exe", "x"))

    def run_cli(self, *words):
        self.addCleanup(setattr, ui, "_ENABLED", ui._ENABLED)        # --no-color is for this run only
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(list(words) + ["--no-color"])
        return code, out.getvalue()

    def test_command_never_replaces_a_strangers_file(self):
        source = self.path("n.md", "Hello pump")
        with open(self.out, "wb") as fh:
            fh.write(b"%PDF someone else's")
        self.assertEqual(self.run_cli("pdf", source, self.out)[0], 2)
        with open(self.out, "rb") as fh:
            self.assertIn(b"someone else's", fh.read())
        mine = self.path("n.pdf")
        self.assertEqual(self.run_cli("pdf", source)[0], 0)
        self.assertEqual(self.run_cli("pdf", source)[0], 0)          # its own it may
        self.assertIn("Hello pump", self.read(mine))

    def test_new_invoice_round_trip(self):
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.dir)
        self.assertEqual(self.run_cli("pdf", "new", "invoice")[0], 0)
        self.assertEqual(self.run_cli("pdf", "new", "invoice")[0], 2)
        self.assertEqual(self.run_cli("pdf", "invoice.json")[0], 0)
        with open("invoice.json", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), invoice.SAMPLE)
        os.chdir(here)

    def test_when_pdf_is_the_command(self):
        self.assertIsNone(cli._pdf_arguments(["pdf", "reader banao"]))
        self.assertIsNone(cli._pdf_arguments(["pdf", "files", "list"]))
        self.assertIsNone(cli._pdf_arguments(["pdf"]))
        self.assertEqual(cli._pdf_arguments(["pdf", "gone.md"]), ("gone.md", None))

    def test_tool(self):
        asked = []
        ctx = tools.Context(self.dir, config.load(), permit=lambda *a, **k: asked.append(a) or True)
        tool = tools.get("doc").fn
        self.path("n.md", "Hello pump")
        self.assertIn("Wrote", tool(ctx, "a.pdf", source="n.md").content)
        self.assertIn("Wrote", tool(ctx, "b.pdf", content="# Hi\n\nthere").content)
        self.assertIn("1 page", tool(ctx, "c.pdf", data={**BASE, "items": [{"name": "x", "rate": 5}]}).content)
        self.assertEqual(len(asked), 3)
        self.assertTrue(tool(ctx, "d.pdf", content="x", source="n.md").error)
        self.assertTrue(tool(ctx, "d.pdf", action="write").error)
        ctx.permit = lambda *a, **k: False
        self.assertTrue(tool(ctx, "d.pdf", content="x").error)
        self.assertFalse(os.path.exists(self.path("d.pdf")))


if __name__ == "__main__":
    unittest.main()
