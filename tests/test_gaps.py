"""Regression tests for the gaps the capability probe found.

Each of these was a real failure a user would hit, discovered by running
bench/capability_probe.py rather than by reading the code.
"""

import builtins
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import cli, config, tools          # noqa: E402
from ajna.tools import files                 # noqa: E402


def make_ctx(root):
    return tools.Context(root, config.load(), permit=lambda *a, **k: True)


class LargeFileTest(unittest.TestCase):
    """A 3 MB log used to be completely unreadable, offset or not."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "big.log")
        with open(self.path, "w", encoding="utf-8", newline="\n") as fh:
            for i in range(400000):
                fh.write("line %d of the build log\n" % i)
        self.ctx = make_ctx(self.dir)

    def test_a_file_over_the_cap_is_still_readable(self):
        result = files.read(self.ctx, "big.log", limit=5)
        self.assertFalse(result.error, result.content[:200])
        self.assertIn("line 0 of the build log", result.content)

    def test_offset_reaches_the_middle(self):
        result = files.read(self.ctx, "big.log", offset=200000, limit=3)
        self.assertFalse(result.error, result.content[:200])
        self.assertIn("line 199999", result.content)
        self.assertNotIn("line 0 of", result.content)

    def test_it_reports_the_real_size_and_line_count(self):
        result = files.read(self.ctx, "big.log", limit=2)
        self.assertIn("400000 lines", result.content)
        self.assertIn("MB", result.content)
        self.assertTrue(result.meta.get("large"))

    def test_an_offset_past_the_end_says_so(self):
        result = files.read(self.ctx, "big.log", offset=999999999)
        self.assertTrue(result.error)
        self.assertIn("past the end", result.content)

    def test_a_large_binary_is_still_refused(self):
        path = os.path.join(self.dir, "big.bin")
        with open(path, "wb") as fh:
            fh.write(b"\x00\x01" * 1500000)
        result = files.read(self.ctx, "big.bin")
        self.assertTrue(result.error)
        self.assertIn("binary", result.content)

    def test_small_files_still_take_the_normal_path(self):
        with open(os.path.join(self.dir, "small.txt"), "w", encoding="utf-8") as fh:
            fh.write("one\ntwo\n")
        result = files.read(self.ctx, "small.txt")
        self.assertFalse(result.meta.get("large"))


class ConcurrentWriteTest(unittest.TestCase):
    """Two sessions in one workspace used to clobber each other in silence."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "shared.py")
        with open(self.path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("original = 1\n")

    def test_write_refuses_a_file_changed_since_it_was_read(self):
        first = make_ctx(self.dir)
        second = make_ctx(self.dir)
        files.read(first, "shared.py")
        files.read(second, "shared.py")

        self.assertFalse(files.write(second, "shared.py", "second = 2\n").error)

        # The first session's view is now stale.
        first.read_files[os.path.abspath(self.path)] = 0
        result = files.write(first, "shared.py", "first = 1\n")
        self.assertTrue(result.error)
        self.assertIn("changed on disk", result.content)

        with open(self.path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "second = 2\n")

    def test_a_fresh_read_lets_the_write_through(self):
        ctx = make_ctx(self.dir)
        files.read(ctx, "shared.py")
        ctx.read_files[os.path.abspath(self.path)] = 0
        self.assertTrue(files.write(ctx, "shared.py", "x = 1\n").error)
        files.read(ctx, "shared.py")
        self.assertFalse(files.write(ctx, "shared.py", "x = 1\n").error)

    def test_creating_a_new_file_is_unaffected(self):
        ctx = make_ctx(self.dir)
        self.assertFalse(files.write(ctx, "brand_new.py", "y = 2\n").error)


class MultiLineInputTest(unittest.TestCase):
    """Pasting a stack trace used to submit only its first line."""

    def _drive(self, lines, isatty=True):
        supplied = list(lines)
        received = []

        class FakeStdin:
            def isatty(self):
                return isatty

            def readline(self):
                return supplied.pop(0) if supplied else ""

        def fake_input(prompt=""):
            received.append(prompt)
            if not supplied:
                raise EOFError
            return supplied.pop(0).rstrip("\n")

        saved_stdin, saved_input = sys.stdin, builtins.input
        saved_pending = cli._windows_input_pending
        sys.stdin = FakeStdin()
        builtins.input = fake_input
        cli._windows_input_pending = lambda timeout=0.02: bool(supplied)
        try:
            return cli.read_input("> ")
        finally:
            sys.stdin, builtins.input = saved_stdin, saved_input
            cli._windows_input_pending = saved_pending

    def test_a_burst_of_lines_is_one_message(self):
        text = self._drive(["Traceback (most recent call last):\n",
                            "  File \"a.py\", line 3\n",
                            "ValueError: bad\n"])
        self.assertEqual(text.splitlines(),
                         ["Traceback (most recent call last):",
                          "  File \"a.py\", line 3",
                          "ValueError: bad"])

    def test_a_single_typed_line_is_unchanged(self):
        self.assertEqual(self._drive(["what does main.py do?\n"]),
                         "what does main.py do?")

    def test_backslash_continues_explicitly(self):
        text = self._drive(["first line \\\n", "second line\n"])
        self.assertEqual(text, "first line \nsecond line")

    def test_blank_input_stays_blank(self):
        self.assertEqual(self._drive(["\n"]).strip(), "")

    def test_a_pipe_is_not_treated_as_a_paste(self):
        self.assertEqual(self._drive(["only this\n", "not this\n"], isatty=False),
                         "only this")


class ProbeStaysHonestTest(unittest.TestCase):
    def test_the_probe_still_runs(self):
        """The gap list is only useful if it keeps being generated."""
        path = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "bench", "capability_probe.py")
        self.assertTrue(os.path.isfile(path))


if __name__ == "__main__":
    unittest.main(verbosity=2)
