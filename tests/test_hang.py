"""Tests for hang detection — easy, medium, complex.

A suite that never finishes reports nothing, which is worse than one that
fails: there is no output to read and no verdict to act on. Two things catch
it. The static check refuses the pattern when the test is written; the runtime
one names the test that stopped when a suite is run.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, testcheck, tools     # noqa: E402
from ajna.tools import files, shell           # noqa: E402

HANGING = textwrap.dedent('''\
    import subprocess, sys, time, unittest


    class T(unittest.TestCase):
        def test_one_passes(self):
            self.assertEqual(1 + 1, 2)

        def test_two_hangs(self):
            proc = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(600)"],
                stdout=subprocess.PIPE, text=True)
            line = proc.stdout.readline()
            self.assertIn("ready", line)
''')


def kinds(source):
    return [p.kind for p in testcheck.check_source(source, "test_x.py")]


# --- easy: the static check -------------------------------------------------

class StaticCheckTest(unittest.TestCase):
    def test_a_pipe_read_is_flagged(self):
        self.assertIn("blocking_pipe_read", kinds(HANGING))

    def test_it_is_flagged_in_a_helper_too(self):
        """setUp and start_server() hang the suite just as surely as a test."""
        source = textwrap.dedent('''\
            import subprocess, unittest

            class T(unittest.TestCase):
                def start_server(self):
                    self.proc = subprocess.Popen(["s"], stdout=subprocess.PIPE)
                    while True:
                        line = self.proc.stdout.readline()
                        if "listening" in line:
                            break

                def test_it(self):
                    self.start_server()
                    self.assertTrue(True)
        ''')
        problems = [p for p in testcheck.check_source(source, "test_x.py")
                    if p.kind == "blocking_pipe_read"]
        self.assertTrue(problems)
        self.assertEqual(problems[0].function, "start_server")

    def test_a_deadline_in_the_loop_does_not_make_it_safe(self):
        """The deadline is unreachable — that is the whole point of the bug."""
        source = textwrap.dedent('''\
            import subprocess, time, unittest

            class T(unittest.TestCase):
                def test_it(self):
                    proc = subprocess.Popen(["s"], stdout=subprocess.PIPE)
                    start = time.time()
                    while True:
                        line = proc.stdout.readline()
                        if "up" in line:
                            break
                        if time.time() - start > 5:
                            self.fail("did not start")
        ''')
        self.assertIn("blocking_pipe_read", kinds(source))

    def test_the_message_says_what_to_do_instead(self):
        problem = [p for p in testcheck.check_source(HANGING, "test_x.py")
                   if p.kind == "blocking_pipe_read"][0]
        self.assertIn("no timeout", problem.message)
        self.assertIn("Poll", problem.message)


class StaticPrecisionTest(unittest.TestCase):
    def clean(self, label, source):
        problems = [p for p in testcheck.check_source(source, "test_x.py")
                    if p.kind == "blocking_pipe_read"]
        self.assertEqual(problems, [], "%s was flagged" % label)

    def test_subprocess_run_is_fine(self):
        self.clean("subprocess.run", textwrap.dedent('''\
            import subprocess

            def test_it():
                out = subprocess.run(["ls"], capture_output=True).stdout
                assert out
        '''))

    def test_communicate_with_a_timeout_is_fine(self):
        self.clean("communicate", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    out, err = self.proc.communicate(timeout=5)
                    self.assertIn("x", out)
        '''))

    def test_a_read_in_a_thread_with_a_bounded_join_is_fine(self):
        """The recommended fix must not be flagged as the bug."""
        self.clean("bounded thread", textwrap.dedent('''\
            import threading

            def first_line(proc):
                box = []
                reader = threading.Thread(
                    target=lambda: box.append(proc.stdout.readline()))
                reader.daemon = True
                reader.start()
                reader.join(30)
                return box[0] if box else ""
        '''))

    def test_a_thread_joined_without_a_timeout_is_still_flagged(self):
        """A thread is not the point; the deadline is.

        `join()` with no argument waits exactly as long as the read would
        have, so the suite hangs just the same.
        """
        source = textwrap.dedent('''\
            import threading

            def first_line(proc):
                box = []
                reader = threading.Thread(
                    target=lambda: box.append(proc.stdout.readline()))
                reader.start()
                reader.join()
                return box[0]
        ''')
        problems = [p for p in testcheck.check_source(source, "test_x.py")
                    if p.kind == "blocking_pipe_read"]
        self.assertEqual(len(problems), 1, "an unbounded join was exempted")

    def test_string_join_does_not_buy_an_exemption(self):
        """`"\\n".join(lines)` is a call named join with arguments too."""
        source = textwrap.dedent('''\
            import threading

            def test_it(self):
                worker = threading.Thread(target=print)
                worker.start()
                lines = "\\n".join(["a", "b"])
                out = self.proc.stdout.readline()
                assert out
        ''')
        problems = [p for p in testcheck.check_source(source, "test_x.py")
                    if p.kind == "blocking_pipe_read"]
        self.assertEqual(len(problems), 1,
                         "str.join was mistaken for Thread.join")

    def test_reading_an_ordinary_file_is_fine(self):
        self.clean("file read", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    with open("a.txt") as fh:
                        self.assertIn("x", fh.read())
        '''))

    def test_reading_a_log_by_path_is_fine(self):
        self.clean("log file", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    self.assertIn("x", open(self.log_path).readline())
        '''))

    def test_ajnas_own_suite_is_not_flagged(self):
        root = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "tests")
        flagged = []
        for name in sorted(os.listdir(root)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(root, name), encoding="utf-8") as fh:
                source = fh.read()
            flagged += ["%s:%s" % (name, p.function)
                        for p in testcheck.check_source(source, name)
                        if p.kind == "blocking_pipe_read"]
        self.assertEqual(flagged, [], "false positives: %s" % flagged[:5])


# --- medium: the runtime side -----------------------------------------------

class RunnerDetectionTest(unittest.TestCase):
    def test_test_commands_are_recognised(self):
        for command in ("python -m unittest discover", "python -m pytest -q",
                        "npm test", "go test ./...", "cargo test",
                        "yarn test --watch=false", "mvn test"):
            self.assertTrue(shell.looks_like_a_test_run(command), command)

    def test_other_commands_are_not(self):
        for command in ("npm run dev", "python server.py", "git status",
                        "python manage.py runserver", "docker compose up"):
            self.assertFalse(shell.looks_like_a_test_run(command), command)


class HungTestNamingTest(unittest.TestCase):
    def test_unittest_verbose_output(self):
        output = ("test_a (m.T) ... ok\n"
                  "test_b (m.T) ... FAIL\n"
                  "test_c (m.T) ... ")
        self.assertEqual(shell.last_test_started(output), "test_c")

    def test_pytest_verbose_output(self):
        output = ("tests/test_a.py::test_one PASSED\n"
                  "tests/test_b.py::test_hangs ")
        self.assertEqual(shell.last_test_started(output),
                         "tests/test_b.py::test_hangs")

    def test_a_finished_run_names_nothing(self):
        output = "test_a (m.T) ... ok\ntest_b (m.T) ... ok\n"
        self.assertIsNone(shell.last_test_started(output))

    def test_a_run_without_verbose_cannot_be_attributed(self):
        self.assertIsNone(shell.last_test_started("..F.\n"))

    def test_empty_output(self):
        self.assertIsNone(shell.last_test_started(""))
        self.assertIsNone(shell.last_test_started(None))


# --- complex: end to end ----------------------------------------------------

class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cfg = config.load()
        self.cfg["shell"] = "powershell" if os.name == "nt" else "sh"
        self.ctx = tools.Context(self.dir, self.cfg,
                                 permit=lambda *a, **k: True)

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        return path

    def test_a_hanging_suite_is_stopped_and_the_test_is_named(self):
        self.write("test_suite.py", HANGING)
        started = time.time()
        result = shell.shell(self.ctx, "python -m unittest -v", timeout=10)
        took = time.time() - started

        self.assertLess(took, 40, "took %.0fs for a 10s timeout" % took)
        self.assertTrue(result.error)
        self.assertIn("test_two_hangs", result.content)
        self.assertIn("did not finish", result.content)

    def test_it_does_not_call_a_hung_suite_a_dev_server(self):
        """The advice for the two is opposite; the wrong one sends you astray."""
        self.write("test_suite.py", HANGING)
        result = shell.shell(self.ctx, "python -m unittest -v", timeout=10)
        self.assertNotIn("another terminal", result.content)
        self.assertIn("unbounded wait", result.content)

    def test_a_real_server_still_gets_the_server_advice(self):
        self.write("serve.py", "import time\nprint('up', flush=True)\n"
                               "time.sleep(600)\n")
        result = shell.shell(self.ctx, "python serve.py", timeout=6)
        self.assertTrue(result.error)
        self.assertIn("another terminal", result.content)

    def test_a_passing_suite_is_unaffected(self):
        self.write("test_ok.py", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_it(self):
                    self.assertEqual(1 + 1, 2)
        '''))
        result = shell.shell(self.ctx, "python -m unittest -v", timeout=60)
        self.assertFalse(result.error, result.content)

    def test_writing_the_hanging_test_is_refused_before_it_ever_runs(self):
        result = files.write(self.ctx, "test_suite.py", HANGING)
        self.assertTrue(result.error, result.content)
        self.assertIn("pipe", result.content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
