"""What a colleague can send you when it breaks.

There are people using this now, on an exe, on their own machines. When
something fails there, an unhandled exception prints a traceback full of
PyInstaller temp paths -- noise to them -- and what comes back is "it
stopped working". The bug is real and the report is unusable, which is the
same as having no report.

So the value here is not the traceback, which Python already provides. It is
the three things a traceback does not carry: which build was running, what
was typed, and where. Without the first of those especially, three
colleagues on three different exes all report version 0.1.0 and nothing can
be matched to anything.
"""

import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import crash                             # noqa: E402


def a_traceback():
    try:
        raise ValueError("the thing that went wrong")
    except ValueError:
        return sys.exc_info()


class ReportTest(unittest.TestCase):

    def test_it_carries_what_a_traceback_does_not(self):
        report = crash.compose(*a_traceback(), version="0.1.0")
        for needed in ("version", "build", "command", "directory", "platform"):
            self.assertIn(needed, report, needed)

    def test_the_exception_is_still_in_there(self):
        report = crash.compose(*a_traceback(), version="0.1.0")
        self.assertIn("ValueError", report)
        self.assertIn("the thing that went wrong", report)
        self.assertIn("a_traceback", report)

    def test_the_arguments_are_recorded(self):
        """Half of these are only reproducible with the flags that were
        used, and nobody remembers them afterwards."""
        saved = sys.argv
        sys.argv = ["ajna", "--intercept", "-p", "build me a page"]
        try:
            report = crash.compose(*a_traceback())
            self.assertIn("--intercept", report)
            self.assertIn("build me a page", report)
        finally:
            sys.argv = saved

    def test_running_from_source_says_so_rather_than_inventing_a_build(self):
        self.assertEqual(crash.build_stamp(), "source")


class HandlerTest(unittest.TestCase):

    def setUp(self):
        self.saved_hook = sys.excepthook
        self.saved_err = sys.stderr
        sys.stderr = io.StringIO()
        self.addCleanup(self._restore)

    def _restore(self):
        sys.excepthook = self.saved_hook
        sys.stderr = self.saved_err

    def test_it_writes_a_file_and_says_where(self):
        folder = tempfile.mkdtemp()
        saved = os.getcwd()
        os.chdir(folder)
        try:
            handler = crash.install("0.1.0")
            handler(*a_traceback())
            said = sys.stderr.getvalue()
        finally:
            os.chdir(saved)

        self.assertIn("ajna hit a bug", said)
        self.assertIn("send that file", said)
        self.assertIn(crash.REPORT_NAME, said)

    def test_the_message_is_one_calm_line_not_a_dump(self):
        """The traceback goes in the file. On screen it would be noise, and
        noise is why the useful part gets thrown away."""
        folder = tempfile.mkdtemp()
        saved = os.getcwd()
        os.chdir(folder)
        try:
            crash.install("0.1.0")(*a_traceback())
            said = sys.stderr.getvalue()
        finally:
            os.chdir(saved)
        self.assertNotIn("Traceback (most recent call last)", said)

    def test_ctrl_c_is_not_treated_as_a_bug(self):
        """Somebody stopping the program has not found a defect, and telling
        them to send a report would be wrong every single time."""
        seen = []
        sys.excepthook = lambda *a: seen.append(a)
        handler = crash.install("0.1.0")
        try:
            raise KeyboardInterrupt()
        except KeyboardInterrupt:
            handler(*sys.exc_info())
        self.assertEqual(len(seen), 1)
        self.assertNotIn("hit a bug", sys.stderr.getvalue())

    def test_somewhere_writable_is_always_found(self):
        path = crash.where_to_write()
        self.assertTrue(os.path.isdir(os.path.dirname(path)), path)
        self.assertTrue(path.endswith(crash.REPORT_NAME))


if __name__ == "__main__":
    unittest.main()
