"""`ajna ask` and the `library` tool: a quote is shown only if the file says it."""

import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ajna import cli, config, library, tools                       # noqa: E402
from ajna.office import sheets                                     # noqa: E402
from ajna.provider import ProviderError                            # noqa: E402

LEASE = ("# Deposit\nThe deposit is not refundable if the tenant leaves within the first year. "
         "Otherwise it is returned within 21 days.\n\n# Ending\nEither party may terminate by giving "
         "sixty days written notice.\n")


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.docs = os.path.join(self.dir, "docs")
        self.home = os.path.join(self.dir, "home")
        os.makedirs(self.docs)
        patch = mock.patch.object(library, "HOME_DIR", self.home)
        patch.start()
        self.addCleanup(patch.stop)
        self.put("lease.md", LEASE)

    def put(self, name, text):
        path = os.path.join(self.docs, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(text if isinstance(text, bytes) else text.encode("utf-8"))
        return path

    def open(self, target=None):
        lib = library.Library(target or self.docs)
        self.addCleanup(lib.close)
        return lib, lib.sync()


class FindQuoteTest(unittest.TestCase):
    def found(self, quote, text):
        span = library.find_quote(quote, text)
        return span and text[span[0]:span[1]]

    def test_numbers_are_whole(self):
        text = "Pay within 15 days. The fee is 12.5% or 12,000 rupees at -5 degrees."
        for wrong in ("5 days. The fee", "The fee is 12", "or 12", "000 rupees at", "5% or 12,000",
                      "5 degrees outside", "rupees at 5 degrees"):
            self.assertIsNone(self.found(wrong, text), wrong)
        self.assertEqual(self.found("within 15 days", text), "within 15 days")
        self.assertEqual(self.found("the fee is 12.5%", text), "The fee is 12.5%")

    def test_words_are_whole(self):
        self.assertIsNone(self.found("able to pay", "The unable to pay clause"))
        self.assertIsNone(self.found("the ten", "to the tenant"))

    def test_digits_apart_stay_apart(self):
        self.assertIsNone(self.found("total 15 00 rupees", "total 1 500 rupees"))
        self.assertIsNone(self.found("range 510 units", "range 5-10 units"))

    def test_typography_and_broken_lines_do_not_matter(self):
        text = "The tenant\u2019s  notice of termi-\nnation is t he \u201cfinal\u201d one."
        self.assertTrue(self.found("the tenant's notice of termination is the \"final\" one", text))

    def test_markdown_and_table_bars(self):
        self.assertTrue(self.found("Fort Mumbai 2500000", "| 2 | **Fort** | Mumbai | 2500000 |"))

    def test_too_short_or_shortened_is_no_proof(self):
        self.assertIsNone(self.found("notice", "sixty days written notice"))
        self.assertIsNone(self.found("may terminate ... written notice",
                                     "may terminate by giving sixty days written notice"))

    def test_other_scripts(self):
        text = "किराया हर महीने की पाँच तारीख तक देना होगा।"
        self.assertTrue(self.found("हर महीने की पाँच तारीख", text))
        self.assertIn("किराया", library.words(text))


class IndexTest(Case):
    def test_only_changes_are_read_again(self):
        self.put("a.txt", "The gate code changes every Friday morning.")
        lib, state = self.open()
        self.assertEqual((state.files, state.read), (2, 2))
        self.assertEqual(lib.sync().read, 0)
        path = self.put("a.txt", "The gate code changes every Tuesday evening now.")
        os.utime(path, (1, 1))
        self.assertEqual(lib.sync().read, 1)
        self.assertFalse(lib.search("Friday"))
        self.assertTrue(lib.search("Tuesday"))
        os.remove(path)
        self.assertEqual(lib.sync().removed, 1)
        self.assertFalse(lib.search("Tuesday"))
        left = lib.db.execute("select count(*) from postings where passage not in "
                              "(select id from passages)").fetchone()[0]
        self.assertEqual(left, 0)

    def test_places(self):
        sheets.write_xlsx(os.path.join(self.docs, "p.xlsx"),
                          [("Pumps", [["Item", "Price"], ["Marine pump", 24800]])])
        self.put("n.txt", "one\n\nThe boiler is serviced by Hartwell yearly.")
        lib, _ = self.open()
        found = lib.verify("Marine pump | 24800", sections=lib.all_sections())
        self.assertEqual((found.file, found.place), ("p.xlsx", "sheet Pumps, row 2"))
        self.assertIn("Price", found.header)
        found = lib.verify("boiler is serviced by Hartwell", sections=lib.all_sections())
        self.assertEqual(found.place, "line 3")

    def test_long_table_keeps_its_header(self):
        rows = [["Branch", "Cash limit"]] + [["Branch number %d" % i, i * 100] for i in range(1, 400)]
        sheets.write_xlsx(os.path.join(self.docs, "p.xlsx"), [("S", rows)])
        lib, _ = self.open()
        hit = lib.search("Branch number 377")[0]
        self.assertIn("Cash limit", hit.header)
        self.assertIn("37700", hit.text)

    def test_bad_files_are_named_and_the_rest_is_read(self):
        self.put("old.doc", b"\xd0\xcf\x11\xe0junk")
        self.put("broken.pdf", b"%PDF-1.4 nothing here")
        self.put("empty.txt", "")
        self.put("~$lease.docx", b"lock file")
        lib, state = self.open()
        self.assertEqual({name for name, _ in state.problems}, {"old.doc", "broken.pdf", "empty.txt"})
        self.assertTrue(lib.search("deposit"))

    def test_scanned_pages_are_reported(self):
        self.put("scan.pdf", b"%PDF")
        pages = ([(1, "Clause one text", ""), (2, "", "image")], 2)
        with mock.patch("ajna.office.pdf.Document"), \
                mock.patch("ajna.office.pdf.page_texts", return_value=pages):
            _lib, state = self.open()
        self.assertIn("1 of 2 pages", dict(state.problems)["scan.pdf"])

    def test_damaged_index_is_rebuilt(self):
        lib, _ = self.open()
        path = lib.path
        lib.close()
        for tail in ("-wal", "-shm"):
            if os.path.exists(path + tail):
                os.remove(path + tail)
        with open(path, "wb") as fh:
            fh.write(b"not a database at all" * 50)
        lib, state = self.open()
        self.assertEqual(state.read, 1)
        self.assertTrue(lib.search("deposit"))

    def test_html_scripts_are_not_text(self):
        self.put("w.html", "<h1>Fees</h1><script>secret words</script><p>The joining fee is 40 rupees.</p>")
        lib, _ = self.open()
        self.assertFalse(lib.search("secret"))
        self.assertEqual(lib.search("joining fee")[0].heading, "Fees")

    def test_single_file_and_long_line(self):
        path = self.put("long.txt", "Filler sentence number one. " * 400 + "The vault opens at nine.")
        lib, state = self.open(path)
        self.assertEqual(state.files, 1)
        self.assertIn("vault", lib.search("vault opens")[0].text)
        self.assertLess(len(lib.search("vault opens")[0].text), 2 * library.PASSAGE)


class AskTest(Case):
    def ask(self, *replies, question="Can I get the deposit back?"):
        lib, _ = self.open()
        self.prompts = []
        queue = list(replies)

        def complete(messages):
            self.prompts.append(messages[-1]["content"])
            return queue.pop(0)
        return library.ask(lib, question, complete)

    def test_answer_with_proof(self):
        a = self.ask("ANSWER: Not in the first year.\nQUOTE [1]: \"refundable if the tenant leaves\"")
        self.assertEqual((a.status, a.calls), ("answered", 1))
        # The model left the "not" out. The reader still sees it.
        self.assertTrue(a.evidence[0].before.endswith("The deposit is not"))
        self.assertTrue(a.evidence[0].after.startswith("within the first year."))

    def test_invented_quote_is_retried_then_withheld(self):
        bad = "ANSWER: Yes, always.\nQUOTE [1]: The deposit is always refundable on request."
        a = self.ask(bad, bad, bad)
        self.assertEqual((a.status, a.evidence), ("unproven", []))
        self.assertIn("not in the files word for word", self.prompts[1])

    def test_answer_without_a_quote_is_withheld(self):
        self.assertEqual(self.ask(*["ANSWER: Yes."] * 3).status, "unproven")

    def test_one_good_one_bad(self):
        mixed = ("ANSWER: 21 days.\nQUOTE [1]: it is returned within 21 days\n"
                 "QUOTE [1]: the landlord pays interest on it")
        a = self.ask(mixed, mixed)
        self.assertEqual((a.status, len(a.evidence), len(a.dropped)), ("answered", 1, 1))

    def test_figures_without_a_source(self):
        a = self.ask("ANSWER: Within 30 days, after 1 year.\nQUOTE [1]: it is returned within 21 days")
        self.assertIn("30", a.figures)
        a = self.ask("ANSWER: You need 60 days.\nQUOTE [2]: giving sixty days written notice")
        self.assertEqual(a.figures, [])

    def test_searches_with_other_words(self):
        a = self.ask("SEARCH: terminate notice; ending", "ANSWER: 60 din.\nQUOTE [1]: sixty days written notice",
                     question="Kitne din pehle batana hoga?")
        self.assertEqual((a.status, a.calls), ("answered", 2))
        self.assertIn("sixty days", self.prompts[1])

    def test_not_in_the_documents(self):
        a = self.ask("SEARCH: dragon", "SEARCH: wyvern", "NONE", question="Who feeds the dragon?")
        self.assertEqual((a.status, a.calls), ("not_found", 3))

    def test_reply_shapes(self):
        answer, quotes, _ = library.parse_reply(
            "<think>ANSWER: no</think>**ANSWER:** Yes.\nMore.\n- **QUOTE [2]:** \"a b\nc\"\nquote 3: d e")
        self.assertEqual(answer, "Yes.\nMore.")
        self.assertEqual(quotes, [(2, '"a b\nc"'), (3, "d e")])
        self.assertEqual(library.parse_reply("NONE"), ("", [], []))


class CommandTest(Case):
    def run_cli(self, *words, reply=None, key="x"):
        out = io.StringIO()
        client = mock.Mock()
        client.complete.side_effect = reply if isinstance(reply, Exception) else None
        client.complete.return_value = reply
        cfg = config.load({"provider": "groq", "api_key": key, "model": "m"})
        with mock.patch.object(cli, "Client", return_value=client), \
                mock.patch.object(cli.config, "load", return_value=cfg), \
                mock.patch.object(cli, "Agent", side_effect=AssertionError("must not start a session")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(list(words) + ["--no-color"])
        return code, out.getvalue()

    def test_answer(self):
        code, out = self.run_cli("ask", self.docs, "notice?", reply="ANSWER: Sixty.\nQUOTE [1]: sixty days written notice")
        self.assertEqual(code, 0, out)
        self.assertIn("lease.md, line 5", out)
        self.assertIn("1 quote checked", out)

    def test_unproven_answer_is_not_printed(self):
        code, out = self.run_cli("ask", self.docs, "deposit?", reply="ANSWER: Zebra.\nQUOTE [1]: the zebra is free")
        self.assertEqual(code, 1)
        self.assertNotIn("Zebra", out)

    def test_no_model_shows_passages(self):
        with mock.patch.object(cli.config, "needs_key", return_value=True):
            code, out = self.run_cli("ask", self.docs, "deposit refundable")
        self.assertEqual(code, 0)
        self.assertIn("not refundable", out)
        code, out = self.run_cli("ask", self.docs, "deposit", reply=ProviderError("quota used up"))
        self.assertIn("quota used up", out)
        self.assertIn("not refundable", out)

    def test_when_ask_is_the_command(self):
        self.assertEqual(cli._ask_arguments(["ask", self.docs, "a", "b"]), (self.docs, "a b"))
        self.assertEqual(cli._ask_arguments(["ask", "./gone", "q"]), ("./gone", "q"))
        self.assertEqual(cli._ask_arguments(["ask", "what is due?"]), (".", "what is due?"))
        self.assertIsNone(cli._ask_arguments(["ask", "me", "anything"]))
        self.assertIsNone(cli._ask_arguments(["ask"]))
        self.assertEqual(self.run_cli("ask", "./gone", "q")[0], 2)


class ToolTest(Case):
    def test_search_and_check(self):
        ctx = tools.Context(self.docs, config.load())
        tool = tools.get("library")
        self.assertIn("lease.md", tool.fn(ctx, query="deposit").content)
        self.assertIn("deposit is not refundable", tool.fn(ctx, quote="refundable if the tenant").content)
        self.assertIn("NOT FOUND", tool.fn(ctx, quote="deposit is refundable").content)
        self.assertTrue(tool.fn(ctx).error)
        self.assertTrue(tool.fn(ctx, path="gone", query="x").error)

    def test_confined(self):
        ctx = tools.Context(self.docs, config.load(), confine=True)
        with self.assertRaises(tools.OutsideWorkspace):
            tools.get("library").fn(ctx, path="..", query="x")

    def test_offered_when_wanted_and_lazy(self):
        self.assertIn("library", tools.triggered("what does our leave policy say"))
        self.assertNotIn("library", tools.triggered("fix the failing test in parser.py"))
        self.assertNotIn("library", tools.CORE)


if __name__ == "__main__":
    unittest.main()
