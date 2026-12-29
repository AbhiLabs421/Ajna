"""Requirements read, cases kept and counted, and a template filled without harm."""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import cli, config, office, testcases, tools       # noqa: E402
from ajna.office import sheets                               # noqa: E402
from ajna.provider import ProviderError                      # noqa: E402


def item(req, kind="Positive", title=None, **more):
    return dict({"requirement": req, "title": title or "%s %s" % (req, kind), "type": kind, "preconditions": "",
                 "steps": ["Open the page", "2. Press OK"], "data": "x", "expected": "It works", "priority": "High"}, **more)


class Folder(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def path(self, name, text=None):
        path = os.path.join(self.root, name)
        if text is not None:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        return path


class RequirementsTest(Folder):
    def ids(self, text):
        return [r.id for r in testcases.requirements(text)]

    def test_the_blank_brs_reads_back(self):
        path = self.path("b.docx")
        testcases.new_brs(path)
        found = testcases.requirements(office.extract(path))
        self.assertEqual([r.id for r in found], ["BR-01", "BR-02", "BR-03", "NFR-01"])
        self.assertEqual(found[0].module, "Business requirements")
        self.assertIn("Acceptance criteria: The dashboard opens", found[0].text)
        self.assertEqual([r.has_limit for r in found], [False, True, True, True])

    def test_ids_in_other_shapes(self):
        self.assertEqual(self.ids("### FR-LOGIN-2: Log in\nThe user logs in.\n\n- **US 14** Reset a password\n"
                                  "1. [REQ_3.1] Export to Excel\n"), ["FR-LOGIN-2", "US 14", "REQ_3.1"])
        self.assertEqual(self.ids("LOGIN-01 must open\nLOGIN-02 must close\nISO-27001 is followed\nTC-01 old case\n"
                                  "PARIS-7 is a place"), ["LOGIN-01", "LOGIN-02"])

    def test_text_under_an_id_belongs_to_it(self):
        found = testcases.requirements("BR-1 Refunds\nPaid within 7 days.\nBy bank transfer.\n\n## Next\nNot part of it.")
        self.assertEqual(found[0].text, "Refunds Paid within 7 days. By bank transfer.")

    def test_a_second_mention_is_not_a_second_requirement(self):
        found = testcases.requirements("BR-1: The first text\nBR-2: Other\n\n| BR 1 | done |\n| BR-2 | open |\n")
        self.assertEqual([(r.id, r.text) for r in found], [("BR-1", "The first text"), ("BR-2", "Other")])

    def test_without_ids_the_must_sentences_are_numbered(self):
        found = testcases.requirements("# Shop\nWelcome to the shop document.\n- The cart must keep 50 items. It is blue.\n"
                                       "Customer ko OTP 30 second mein milna hona chahiye.\n")
        self.assertEqual([(r.id, r.given) for r in found], [("REQ-001", False), ("REQ-002", False)])
        self.assertEqual(found[0].text, "The cart must keep 50 items.")
        self.assertEqual(testcases.requirements("Nothing here."), [])


class CasesTest(Folder):
    def reqs(self, n=4):
        return [testcases.Requirement("BR-%02d" % i, "A name must have at most 20 characters") for i in range(1, n + 1)]

    def test_replies_in_the_shapes_models_send(self):
        batch = self.reqs(2)
        plain = json.dumps([item("BR-01"), item("br 02")])
        for reply in (plain, "Here you are:\n```json\n%s\n```\nDone." % plain, json.dumps({"test_cases": json.loads(plain)}),
                      plain[:-1] + ', {"requirement": "BR-01", "title": "cut o'):
            self.assertEqual([c["requirement"] for c in testcases.read_cases(reply, batch)], ["BR-01", "BR-02"], reply[:40])
        self.assertEqual(testcases.read_cases(plain, batch)[0]["steps"], "1. Open the page\n2. Press OK")
        for bad in (None, "", "sorry", "[1, 2]", json.dumps([item("BR-99")]), json.dumps([item("BR-01", steps=[])])):
            self.assertEqual(testcases.read_cases(bad, batch), [])

    def test_a_requirement_left_out_is_asked_for_again_and_then_reported(self):
        asked = []

        def model(messages):
            text = messages[1]["content"]
            asked.append(text.count("BR-"))
            return json.dumps([item(r.id, k) for r in self.reqs() if r.id in text and r.id != "BR-02"
                               for k in (("Positive", "Negative", "Boundary") if r.id == "BR-01" else ("Positive", "Positive"))])
        reqs = self.reqs()
        cases, trouble = testcases.write_cases(reqs, model)
        self.assertEqual(asked, [3, 1, 1])
        self.assertIsNone(trouble)
        self.assertEqual([c["id"] for c in cases], ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"])
        cover = testcases.coverage(reqs, cases)
        self.assertEqual([row[7] for row in cover[1:]],
                         ["", "NO TEST CASE", "no negative or boundary case", "no negative or boundary case"])
        self.assertIn("5 test cases (3 positive, 1 negative, 1 boundary) for 3 of 4 requirements",
                      testcases.summary(cases, cover))

    def test_a_value_of_the_wrong_length_is_pointed_out(self):
        for title, data, wrong in (("Password of 20 characters accepted", "password: Abcdefghij1klmnopqr", "has 19"),
                                   ("Password of 8 characters accepted", "password: Abcdef1g", ""),
                                   ("OTP with 6 digits", "12345", "has 5"), ("PIN with 4 digits", "PIN=abc", ""),
                                   ("Password with fewer than 8 characters", "password: abc", ""),
                                   ("Password of 9 characters", "email: a@b.c, password: abc", "")):
            found = testcases.wrong_length({"title": title, "data": data})
            self.assertTrue(wrong in found if wrong else not found, (title, found))
        cases, _ = testcases.write_cases(self.reqs(1), lambda m: json.dumps(
            [item("BR-01", title="Name of 20 characters", data="name: Al")]))
        self.assertIn("has 2", cases[0]["remarks"])
        self.assertIn("TC-001: check the test data", testcases.summary(cases, testcases.coverage(self.reqs(1), cases)))

    def test_what_was_written_before_a_limit_is_kept(self):
        def model(messages):
            if "BR-04" in messages[1]["content"]:
                raise ProviderError("rate limited: try again in 3 hours\nmore")
            return json.dumps([item(r.id) for r in self.reqs(3)])
        source, out = self.path("r.md", "\n".join("BR-%02d: text %d" % (i, i) for i in range(1, 5))), self.path("o.xlsx")
        cases, cover, notes = testcases.make(source, out, model)
        self.assertEqual((len(cases), cover[4][7]), (3, "NO TEST CASE"))
        self.assertIn("rate limited: try again in 3 hours", notes[0])
        self.assertTrue(os.path.exists(out))

    def test_the_workbook_holds_text_exactly(self):
        case = dict(testcases.read_cases(json.dumps([item("BR-01", data="=HYPERLINK(1)", expected="007")]), self.reqs(1))[0],
                    id="TC-001")
        out = self.path("o.xlsx")
        testcases.save(out, [case], testcases.coverage(self.reqs(1), [case]))
        book = sheets.Workbook(out)
        self.assertEqual(book.sheet_names, ["Test Cases", "Coverage"])
        grid = book.grid("Test Cases")
        self.assertEqual([grid[0, c] for c in range(13)], list(testcases.COLUMNS))
        self.assertEqual((grid[1, 7], grid[1, 8]), ("=HYPERLINK(1)", "007"))
        self.assertEqual(book.formulas("Test Cases"), {})
        self.assertEqual(book.grid("Coverage")[1, 2], 1)
        book.archive.close()


class TemplateTest(Folder):
    HEAD = ["S.No", "TC ID", "BRS Ref", "Test Scenario", "Test Steps", "Expected Result", "Status"]

    def template(self, below=()):
        path = self.path("company.xlsx")
        rows = [["ACME Bank"], [], self.HEAD] + [list(r) for r in below]
        sheets.write_xlsx(path, [("Read me", [["Do not change"]]), ("UAT", rows)], looks=[None, {"widths": [9] * 7}])
        return path

    def cases(self, n=3):
        reqs = [testcases.Requirement("BR-01", "x")]
        made = testcases.read_cases(json.dumps([item("BR-01", title="Case <%d> & more" % i) for i in range(n)]), reqs)
        return [dict(c, id="TC-%03d" % i) for i, c in enumerate(made, 1)]

    def fill(self, below=(), n=3):
        source, out = self.template(below), self.path("out.xlsx")
        name, row, missing = testcases.fill_template(source, out, self.cases(n))
        book = sheets.Workbook(out)
        self.addCleanup(book.archive.close)
        return source, out, row, missing, book.grid("UAT")

    def test_it_fills_the_right_columns_and_leaves_the_rest(self):
        source, out, row, missing, grid = self.fill([[n] + [""] * 6 for n in (1, 2, 3, 4)])
        self.assertEqual(row, 4)
        self.assertEqual([grid[3, c] for c in range(1, 4)], ["TC-001", "BR-01", "Case <0> & more"])
        self.assertEqual([grid[r, 0] for r in range(3, 7)], [1, 2, 3, 4])
        self.assertEqual((grid[0, 0], grid[2, 1]), ("ACME Bank", "TC ID"))
        self.assertEqual(missing, ["Module", "Type", "Priority"])
        self.assertEqual(grid[3, 4], "1. Open the page\n2. Press OK\nTest data: x")
        with zipfile.ZipFile(source) as a, zipfile.ZipFile(out) as b:
            self.assertEqual(sorted(a.namelist()), sorted(b.namelist()))
            for name in a.namelist():
                self.assertEqual(a.read(name) == b.read(name), name != "xl/worksheets/sheet2.xml", name)
            self.assertIn(b's="5"', b.read("xl/worksheets/sheet2.xml").split(b'r="B4"')[1][:8])

    def test_cases_already_there_are_kept(self):
        old = [1, "TC-OLD", "BR-9", "Old case", "steps", "fine", "Pass"]
        _s, _o, row, _m, grid = self.fill([old])
        self.assertEqual((row, grid[3, 1], grid[4, 1]), (5, "TC-OLD", "TC-001"))

    def test_text_below_the_table_is_not_written_over(self):
        _s, _o, row, _m, grid = self.fill([[], ["", "Prepared by: Ravi"]])
        self.assertEqual((row, grid[4, 1], grid[5, 1]), (6, "Prepared by: Ravi", "TC-001"))

    def test_a_file_without_the_table_is_refused_before_the_model_is_asked(self):
        path = self.path("t.xlsx")
        sheets.write_xlsx(path, [("A", [["Name", "Age"]])])
        with self.assertRaisesRegex(office.OfficeError, "Expected Result"):
            testcases.make(self.path("r.md", "BR-1: a rule"), self.path("o.xlsx"), self.fail, template=path)


class CommandTest(Folder):
    def test_what_is_a_command_and_what_is_a_prompt(self):
        a = cli._testcase_arguments
        self.assertEqual(a(["testcases", "brs.docx"]), ("brs.docx", None, None))
        self.assertEqual(a(["testcases", "brs.docx", "o.xlsx", "--template", "t.xlsx"]), ("brs.docx", "o.xlsx", "t.xlsx"))
        for words in (["testcases"], ["testcases", "for", "the", "parser"], ["testcases", "b.docx", "--template"], ["test"]):
            self.assertIsNone(a(words), words)
        self.assertTrue(cli._brs_arguments(["brs", "new"]))
        self.assertFalse(cli._brs_arguments(["brs", "new", "please"]))

    def test_an_earlier_file_is_never_written_over(self):
        source = self.path("r.md", "BR-01: a rule")
        client = mock.Mock(complete=lambda *a, **k: json.dumps([item("BR-01"), item("BR-01", "Negative")]))
        with redirect_stdout(io.StringIO()):
            self.assertEqual([cli._testcases({}, [source], client) for _ in range(2)], [0, 0])
            self.assertEqual(cli._testcases({}, [source, self.path("r-testcases.xlsx")], client), 2)
            self.assertEqual([cli._new_brs([self.path("b.docx")]) for _ in range(2)], [0, 2])
        self.assertTrue(os.path.exists(self.path("r-testcases-2.xlsx")))

    def test_the_tool_is_brought_by_the_wording_and_asks_first(self):
        for text in ("is BRS se test cases bana do", "write test scenarios for login"):
            self.assertIn("testcases", tools.triggered(text))
        self.assertNotIn("testcases", tools.triggered("fix the failing test"))
        tools.load()
        tool, asked = tools.REGISTRY["testcases"], []
        ctx = tools.Context(self.root, config.Config(config.DEFAULTS), permit=lambda *a: asked.append(a) or False)
        self.assertTrue(tool.fn(ctx, path="b.docx", action="brs").error)
        self.assertEqual(asked, [("write", "b.docx")])
        ctx.permit = None
        self.assertFalse(tool.fn(ctx, path="b.docx", action="brs").error)
        self.assertIn("left alone", tool.fn(ctx, path="b.docx", action="brs").content)


if __name__ == "__main__":
    unittest.main()
