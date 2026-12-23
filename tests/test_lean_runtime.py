"""Startup cost and memory, held to what was measured.

Each test here guards a number that was bought with a specific change, so a
later edit that quietly undoes it fails instead of slowly making ajna fat:
heavy modules stay unloaded until used, a size cap is never allocated up
front, a spreadsheet is streamed, and grep's prefilters never change what
grep finds.
"""

import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tracemalloc
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ajna import capped, config, lazy, tools    # noqa: E402

HEAVY = ("sqlite3", "tarfile", "zipfile", "urllib.request", "http.client",
         "email.parser", "xml.etree.ElementTree", "csv", "uuid",
         "concurrent.futures", "ajna.office.sheets", "ajna.office.pdf", "ajna.hunt")


class StartupTest(unittest.TestCase):
    def test_loading_every_tool_loads_none_of_the_heavy_modules(self):
        code = ("import sys; sys.path.insert(0, %r)\n"
                "from ajna import cli, tools; tools.load()\n"
                "print(','.join(m for m in %r if m in sys.modules))" % (ROOT, HEAVY))
        done = subprocess.run([sys.executable, "-I", "-c", code],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-800:])
        self.assertEqual(done.stdout.strip(), "",
                         "imported at startup; make it lazy.module(...)")

    def test_lazy_module(self):
        mod = lazy.module("colorsys")          # small, rarely imported
        if "colorsys" not in sys.modules:
            self.assertIn("not loaded", repr(mod))
        self.assertAlmostEqual(mod.rgb_to_hsv(1, 0, 0)[0], 0.0)
        self.assertIn("colorsys", sys.modules)
        self.assertIs(lazy.module("os"), os, "an already-loaded module comes back as is")


class CappedReadTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_a_big_cap_costs_nothing_on_a_small_file(self):
        path = os.path.join(self.dir, "small")
        with open(path, "wb") as fh:
            fh.write(b"x" * 1000)
        tracemalloc.start()
        try:
            data = capped.read_path(path, 64 * 1024 * 1024)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(data, b"x" * 1000)
        self.assertLess(peak, 1024 * 1024, "fh.read(cap) allocated the cap: 67 MB")

    def test_over_the_cap_is_detectable(self):
        path = os.path.join(self.dir, "big")
        with open(path, "wb") as fh:
            fh.write(b"y" * 5000)
        self.assertEqual(len(capped.read_path(path, 100)), 101)

    def test_streams_without_a_size(self):
        self.assertEqual(capped.read(io.BytesIO(b"z" * 10), 100), b"z" * 10)
        self.assertEqual(len(capped.read(io.BytesIO(b"z" * 1000), 100)), 101)


class GrepPrefilterTest(unittest.TestCase):
    """The prefilters skip files; they must never skip a file with a match."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        files = {
            "crlf.py": b"import os\r\nx = 1\r\n",
            "kelvin.txt": "Kelvin scale\n".encode("utf-8"),
            "long_s.txt": "the ſun\n".encode("utf-8"),
            "latin1.txt": "caf\xe9 main\n".encode("latin-1"),
            "plain.txt": b"nothing here\n",
            "mac.txt": b"first\rsecond\r",
        }
        for name, data in files.items():
            with open(os.path.join(self.dir, name), "wb") as fh:
                fh.write(data)
        tools.load()
        self.ctx = tools.Context(self.dir, config.load())

    def grep(self, **args):
        return tools.REGISTRY["grep"].fn(self.ctx, **args).content

    def test_anchors_on_crlf_and_cr_files(self):
        self.assertIn("crlf.py:1", self.grep(pattern="^import os$"))
        self.assertIn("mac.txt:2", self.grep(pattern="^second$"))

    def test_case_folding_beyond_ascii(self):
        # re's IGNORECASE pairs k with the Kelvin sign and s with the long s;
        # a byte-level check would have missed both.
        self.assertIn("kelvin.txt", self.grep(pattern="kelvin", ignore_case=True))
        self.assertIn("long_s.txt", self.grep(pattern="sun", ignore_case=True))

    def test_literals_and_regexes(self):
        self.assertIn("latin1.txt", self.grep(pattern=r"\bmain\b"))
        self.assertIn("latin1.txt", self.grep(pattern="caf\xe9"))
        self.assertNotIn("plain.txt", self.grep(pattern="main"))

    def test_required_literal(self):
        from ajna.tools.search import _required_literal as lit
        self.assertEqual(lit(re.compile(r"\bmain\b")), b"main")
        self.assertEqual(lit(re.compile(r"class \w+Error")), b"class ")
        self.assertIsNone(lit(re.compile("a|bc")))
        self.assertIsNone(lit(re.compile("(abc)d")))
        self.assertEqual(lit(re.compile("ab?cd")), b"cd")


class StreamingTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_a_large_sheet_is_streamed(self):
        from ajna.office import sheets
        path = os.path.join(self.dir, "big.xlsx")
        rows = [["id", "name", "value"]] + [[i, "row %d" % i, i * 1.5] for i in range(30000)]
        sheets.write_xlsx(path, [("Data", rows)])
        del rows
        tracemalloc.start()
        try:
            text = sheets.render_all(path)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertIn("30001 rows x 3 columns", text)
        self.assertIn("| 200 | 198 | row 198 | 297 |", text)
        self.assertLess(peak, 25 * 1024 * 1024,
                        "the whole sheet was held in memory (%.0f MB)" % (peak / 1e6))
        book = sheets.Workbook(path)
        self.addCleanup(book.close)
        self.assertEqual(book.rows("Data", "B29000:C29000")[2], [["row 28998", 43497]])
        self.assertEqual(sheets.find(book, "row 29999"), ["Data!B30001: row 29999"])

    def test_pdf_reading_does_not_allocate_the_size_cap(self):
        from ajna.office import pdf
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        from test_office import build_pdf, simple_doc
        path = os.path.join(self.dir, "a.pdf")
        with open(path, "wb") as fh:
            fh.write(build_pdf(simple_doc(b"BT /F1 12 Tf 10 10 Td (hello) Tj ET")))
        tracemalloc.start()
        try:
            text = pdf.read(path)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertIn("hello", text)
        self.assertLess(peak, 5 * 1024 * 1024, "a 200 MB cap was allocated up front")


if __name__ == "__main__":
    unittest.main()
