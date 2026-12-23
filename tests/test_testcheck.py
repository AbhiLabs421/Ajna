"""Tests for the vacuous-test detector — easy, medium, complex.

This check exists to stop a test that cannot fail from being mistaken for
evidence. The risk is the reverse: a check that fires on good tests would
train people to ignore it, so the precision tests here matter more than the
detection ones. It runs over this project's own suite, which is 400-odd real
tests, and must report nothing.
"""

import ast
import os
import shutil
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, testcheck, tools     # noqa: E402
from ajna.tools import files                  # noqa: E402


def kinds(source):
    return [p.kind for p in testcheck.check_source(source, "test_x.py")]


# --- easy: which files are even looked at -----------------------------------

class FileDetectionTest(unittest.TestCase):
    def test_test_files_are_recognised(self):
        for path in ("test_thing.py", "thing_test.py", "tests.py",
                     os.path.join("tests", "anything.py"),
                     os.path.join("src", "test", "helper.py")):
            self.assertTrue(testcheck.is_test_file(path), path)

    def test_ordinary_source_is_left_alone(self):
        for path in ("app.py", "models.py", os.path.join("src", "server.py"),
                     "contest.py", "latest.py"):
            self.assertFalse(testcheck.is_test_file(path), path)

    def test_non_python_is_ignored(self):
        self.assertFalse(testcheck.is_test_file("test_thing.txt"))

    def test_a_file_that_does_not_parse_yields_nothing(self):
        self.assertEqual(testcheck.check_source("def broken(:\n", "test_x.py"), [])

    def test_a_file_with_no_tests_yields_nothing(self):
        self.assertEqual(testcheck.check_source("def helper():\n    pass\n"), [])


# --- easy: the two patterns -------------------------------------------------

class DetectionTest(unittest.TestCase):
    def test_assertions_reachable_only_on_an_exception(self):
        """The bug this was built for, in its original shape."""
        source = textwrap.dedent('''\
            import unittest, urllib.request, urllib.error

            class T(unittest.TestCase):
                def test_redirect(self):
                    try:
                        urllib.request.urlopen("http://x/abc")
                    except urllib.error.HTTPError as e:
                        self.assertEqual(e.code, 302)
                        self.assertEqual(e.headers["Location"], "http://y/")
        ''')
        self.assertIn("unreachable_assertions", kinds(source))

    def test_a_test_with_no_assertion_at_all(self):
        source = textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it_runs(self):
                    result = compute()
                    print(result)
        ''')
        self.assertIn("no_assertions", kinds(source))

    def test_the_message_names_the_function_and_the_line(self):
        source = textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_redirect(self):
                    try:
                        go()
                    except ValueError as e:
                        self.assertEqual(str(e), "x")
        ''')
        problem = testcheck.check_source(source, "test_x.py")[0]
        self.assertEqual(problem.function, "test_redirect")
        self.assertEqual(problem.line, 8)
        self.assertIn("assertRaises", problem.message)

    def test_bare_assert_statements_count(self):
        source = textwrap.dedent('''\
            def test_thing():
                try:
                    go()
                except ValueError as e:
                    assert str(e) == "x"
        ''')
        self.assertIn("unreachable_assertions", kinds(source))


# --- medium: precision, which is the whole game -----------------------------

class NoFalsePositiveTest(unittest.TestCase):
    def check_clean(self, label, source):
        problems = testcheck.check_source(source, "test_x.py")
        self.assertEqual(problems, [],
                         "%s was flagged: %s"
                         % (label, problems[0].message if problems else ""))

    def test_assertraises_as_a_context_manager(self):
        self.check_clean("assertRaises", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    with self.assertRaises(ValueError):
                        int("x")
        '''))

    def test_pytest_raises(self):
        self.check_clean("pytest.raises", textwrap.dedent('''\
            import pytest

            def test_it():
                with pytest.raises(ValueError):
                    int("x")
        '''))

    def test_a_fail_at_the_end_of_the_try_makes_the_handler_reachable(self):
        self.check_clean("fail() in try", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    try:
                        int("x")
                        self.fail("should have raised")
                    except ValueError as e:
                        self.assertIn("invalid", str(e))
        '''))

    def test_an_else_clause_that_fails_makes_the_handler_reachable(self):
        self.check_clean("else: fail()", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    try:
                        int("x")
                    except ValueError as e:
                        self.assertIn("invalid", str(e))
                    else:
                        self.fail("should have raised")
        '''))

    def test_fail_inside_the_handler_means_this_must_not_raise(self):
        """The correct way to assert an operation succeeds.

        Counting fail() as an assertion flagged a real, correct test in this
        project's own suite, which is how this exception came to exist.
        """
        self.check_clean("fail() in handler", textwrap.dedent('''\
            import socket, unittest

            class T(unittest.TestCase):
                def test_the_port_is_free(self):
                    probe = socket.socket()
                    try:
                        probe.bind(("127.0.0.1", 8080))
                    except OSError as exc:
                        self.fail("port still held: %s" % exc)
                    finally:
                        probe.close()
        '''))

    def test_an_ordinary_test(self):
        self.check_clean("plain", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    self.assertEqual(1 + 1, 2)
        '''))

    def test_a_try_with_no_assertions_in_the_handler(self):
        self.check_clean("cleanup handler", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    try:
                        value = load()
                    except OSError:
                        value = None
                    self.assertIsNotNone(value)
        '''))

    def test_a_helper_that_is_not_a_test_is_ignored(self):
        self.check_clean("helper", textwrap.dedent('''\
            def check_something(self):
                try:
                    go()
                except ValueError as e:
                    self.assertEqual(str(e), "x")
        '''))

    def test_skiptest_is_not_mistaken_for_a_missing_assertion(self):
        self.check_clean("skip", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    with self.assertRaises(ValueError):
                        go()
        '''))


class OwnSuiteTest(unittest.TestCase):
    """The real precision measurement: this project's own tests."""

    def test_ajnas_own_tests_are_not_flagged(self):
        root = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "tests")
        flagged, scanned = [], 0
        for name in sorted(os.listdir(root)):
            if not name.endswith(".py"):
                continue
            path = os.path.join(root, name)
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            scanned += sum(
                1 for node in ast.walk(ast.parse(source))
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name.startswith("test"))
            for problem in testcheck.check_source(source, path):
                flagged.append("%s:%s %s" % (name, problem.function, problem.kind))

        self.assertGreater(scanned, 300, "the suite should be large by now")
        self.assertEqual(flagged, [],
                         "false positives on real tests: %s" % flagged[:5])


# --- complex: it reaches the model ------------------------------------------

class IntegrationTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.ctx = tools.Context(self.dir, config.load(),
                                 permit=lambda *a, **k: True)

    def write(self, name, body):
        return files.write(self.ctx, name, body)

    def test_writing_a_vacuous_test_comes_back_as_a_failure(self):
        result = self.write("test_api.py", textwrap.dedent('''\
            import unittest, urllib.request, urllib.error

            class T(unittest.TestCase):
                def test_redirect(self):
                    try:
                        urllib.request.urlopen("http://x/abc")
                    except urllib.error.HTTPError as e:
                        self.assertEqual(e.code, 302)
        '''))
        self.assertTrue(result.error, result.content)
        self.assertIn("cannot fail", result.content)
        self.assertIn("test_redirect", result.content)

    def test_the_file_is_still_written_so_it_can_be_repaired(self):
        self.write("test_api.py", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_nothing(self):
                    compute()
        '''))
        self.assertTrue(os.path.isfile(os.path.join(self.dir, "test_api.py")))

    def test_a_good_test_writes_cleanly(self):
        result = self.write("test_api.py", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    self.assertEqual(1 + 1, 2)
        '''))
        self.assertFalse(result.error, result.content)
        self.assertNotIn("cannot fail", result.content)

    def test_ordinary_source_is_never_checked_this_way(self):
        """A `try/except` in application code is not a vacuous test."""
        result = self.write("client.py", textwrap.dedent('''\
            def fetch(url):
                try:
                    return open(url).read()
                except OSError as exc:
                    assert "denied" not in str(exc)
                    return None
        '''))
        self.assertFalse(result.error, result.content)

    def test_the_reason_reaches_the_screen_not_just_the_model(self):
        """A failed write used to print its first line, which said "Created"."""
        from ajna.agent import _why_it_failed

        result = files.write(self.ctx, "test_api.py", textwrap.dedent('''            import unittest

            class T(unittest.TestCase):
                def test_redirect(self):
                    try:
                        go()
                    except ValueError as e:
                        self.assertEqual(str(e), "x")
        '''))
        self.assertTrue(result.error)
        self.assertNotIn("Created", _why_it_failed(result))
        self.assertIn("cannot fail", _why_it_failed(result))

    def test_a_plain_error_still_reports_its_first_line(self):
        from ajna.agent import _why_it_failed
        from ajna.tools import Result

        self.assertEqual(_why_it_failed(Result.fail("no such file")),
                         "Error: no such file")

    def test_editing_a_test_into_a_vacuous_one_is_caught(self):
        self.write("test_api.py", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    self.assertEqual(1 + 1, 2)
        '''))
        files.read(self.ctx, "test_api.py")
        result = files.edit(
            self.ctx, "test_api.py",
            "        self.assertEqual(1 + 1, 2)",
            "        try:\n            go()\n"
            "        except ValueError as e:\n"
            "            self.assertEqual(str(e), 'x')")
        self.assertTrue(result.error, result.content)
        self.assertIn("cannot fail", result.content)


class ForcedExceptionTest(unittest.TestCase):
    """When does a try/except make its handler reachable?

    This is the precision half of the check, and it has needed narrowing
    three times. Each time the fix was about not flagging good tests, never
    about catching more bad ones -- a vacuous-test detector that cries wolf
    gets switched off, and then it catches nothing at all.
    """

    def flagged(self, source):
        return [p.kind for p in testcheck.check_source(source, "t.py")]

    def test_a_bare_fail_at_the_end_forces_it(self):
        self.assertNotIn("unreachable_assertions", self.flagged("""
def test_x(self):
    try:
        risky()
        self.fail("should raise")
    except ValueError as exc:
        self.assertIn("bad", str(exc))
"""))

    def test_a_fail_inside_a_with_forces_it_too(self):
        """The shape that was being flagged wrongly.

        `with urlopen(...) as r: self.fail(...)` puts the fail one level down,
        so the last statement of the try body is a `With` and the rule could
        not see it. The handler is plainly reachable.
        """
        self.assertNotIn("unreachable_assertions", self.flagged("""
def test_x(self):
    try:
        with urlopen(req) as response:
            self.fail("that should not have worked")
    except HTTPError as exc:
        self.assertEqual(exc.code, 413)
"""))

    def test_nested_withs_still_count(self):
        self.assertNotIn("unreachable_assertions", self.flagged("""
def test_x(self):
    try:
        with a() as p:
            with b() as q:
                self.fail("should raise")
    except OSError as exc:
        self.assertEqual(exc.errno, 2)
"""))

    def test_a_fail_inside_an_if_does_not_force_it(self):
        """The line the fix must not cross.

        `if value: self.fail()` fails conditionally. Treating that as
        compulsory would blind the check to exactly the shape it exists for.
        """
        self.assertIn("unreachable_assertions", self.flagged("""
def test_x(self):
    try:
        value = risky()
        if value:
            self.fail("should raise")
    except ValueError as exc:
        self.assertIn("bad", str(exc))
"""))

    def test_no_fail_at_all_is_still_caught(self):
        self.assertIn("unreachable_assertions", self.flagged("""
def test_x(self):
    try:
        risky()
    except ValueError as exc:
        self.assertIn("bad", str(exc))
"""))

    def test_an_else_that_fails_forces_it(self):
        self.assertNotIn("unreachable_assertions", self.flagged("""
def test_x(self):
    try:
        risky()
    except ValueError as exc:
        self.assertIn("bad", str(exc))
    else:
        self.fail("should have raised")
"""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
