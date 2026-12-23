"""Tests for the thing that actually gets handed to someone else.

The shipped artefact is the one piece of this project most likely to be
broken without anyone noticing: it is built rarely, tested by hand, and a
failure shows up on a machine nobody is watching. So the archive gets built
here and run as a subprocess, which is the only check that means anything.

The heavier tiers — a portable runtime, a single executable — are not built
in the suite. They take tens of seconds and copy 16 MB, and what they add
over the archive is the interpreter beside it, not ajna.
"""

import os
import subprocess
import sys
import tempfile
import shutil
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import package                                                  # noqa: E402


class StagingTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.count = package.stage_source(self.dir)

    def test_it_stages_the_package(self):
        self.assertGreater(self.count, 20)
        self.assertTrue(os.path.isdir(os.path.join(self.dir, "ajna")))
        self.assertTrue(os.path.isfile(
            os.path.join(self.dir, "ajna", "cli.py")))

    def test_there_is_an_entry_point(self):
        entry = os.path.join(self.dir, "__main__.py")
        self.assertTrue(os.path.isfile(entry))
        with open(entry, encoding="utf-8") as fh:
            self.assertIn("from ajna.cli import main", fh.read())

    def test_tests_and_benchmarks_are_left_out(self):
        """They are not part of what anyone runs, and they are most of the size."""
        for unwanted in ("tests", "bench", "trial", "imagine_demo"):
            self.assertFalse(
                os.path.exists(os.path.join(self.dir, unwanted)),
                "%s was staged into the artefact" % unwanted)

    def test_no_compiled_leftovers(self):
        for base, dirs, files in os.walk(self.dir):
            self.assertNotIn("__pycache__", dirs)
            for name in files:
                self.assertFalse(name.endswith((".pyc", ".pyo")),
                                 "%s should not ship" % name)

    def test_the_imaging_package_comes_along(self):
        """It is the newest subpackage and the easiest one to forget."""
        self.assertTrue(os.path.isfile(
            os.path.join(self.dir, "ajna", "imaging", "synth.py")))


class ArchiveTest(unittest.TestCase):
    """Build the real archive and run it."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.original_dist = package.DIST
        package.DIST = cls.dir
        cls.archive = package.build_pyz(quiet=True)

    @classmethod
    def tearDownClass(cls):
        package.DIST = cls.original_dist
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_the_archive_exists_and_is_not_enormous(self):
        size = os.path.getsize(self.archive)
        self.assertGreater(size, 50 * 1024)
        self.assertLess(size, 2 * 1024 * 1024,
                        "the archive has grown past 2 MB; check what got in")

    def test_it_ships_source_not_bytecode(self):
        """Measured decision, worth keeping honest.

        Compiling ajna's own modules saved 52 ms of startup for 55 KB and an
        artefact nobody can read. Startup is under half a second either way.
        For a project whose claim is that you can read every file it runs,
        that trade is not worth making — so if this ever flips, it should be
        because someone decided to, not because a build step changed.
        """
        with zipfile.ZipFile(self.archive) as zf:
            names = zf.namelist()
        self.assertIn("ajna/cli.py", names)
        self.assertFalse([n for n in names if n.endswith(".pyc")],
                         "bytecode got into the archive")

    def test_it_runs(self):
        result = subprocess.run(
            [sys.executable, self.archive, "--help"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, timeout=120)
        output = result.stdout.decode("utf-8", "replace")
        self.assertIn("ajna", output.lower())
        self.assertIn("usage", output.lower())

    def test_it_runs_from_somewhere_else_entirely(self):
        """A zipapp that only works next to its own source tree is not one."""
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere, True)
        copy = os.path.join(elsewhere, "ajna.pyz")
        shutil.copy2(self.archive, copy)

        env = {k: v for k, v in os.environ.items()
               if k not in ("PYTHONPATH", "PYTHONHOME")}
        result = subprocess.run(
            [sys.executable, copy, "--help"], cwd=elsewhere, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(result.returncode, 0,
                         result.stdout.decode("utf-8", "replace")[-800:])

    def test_the_tools_load_from_inside_the_zip(self):
        """Imports behave differently inside an archive; the registry is where
        that would show up first, and it would show up as a missing tool
        rather than an error."""
        script = ("import sys; sys.path.insert(0, %r);"
                  "from ajna import tools; tools.load();"
                  "print(len(tools.ORDER)); print(','.join(sorted(tools.REGISTRY)))"
                  % self.archive)
        result = subprocess.run(
            [sys.executable, "-c", script],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, timeout=120)
        output = result.stdout.decode("utf-8", "replace")
        self.assertEqual(result.returncode, 0, output[-800:])
        lines = output.strip().splitlines()
        self.assertGreaterEqual(int(lines[0]), 15, output)
        for expected in ("imagine", "recolour", "restyle", "shell", "grep"):
            self.assertIn(expected, lines[1], "%s missing from the archive"
                          % expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class BuildIsVerifiedTest(unittest.TestCase):
    """A build that reports success and cannot run.

    PyInstaller succeeds on source that does not compile. A stray newline in
    cli.py once produced an exe that failed on every launch, and the build
    printed "ok" over it -- the only visible difference was half a megabyte
    of size, because the broken module and everything importing it had been
    silently dropped. That artefact was one step from three colleagues'
    machines. So the build now starts what it made and asks it its version.
    """

    def test_something_that_is_not_a_program_is_refused(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        fake = os.path.join(folder, "ajna.exe")
        with open(fake, "wb") as handle:
            handle.write(b"this is not an executable")
        worked, why = package._it_runs(fake)
        self.assertFalse(worked)
        self.assertTrue(why)

    def test_a_program_that_exits_nonzero_is_refused(self):
        worked, why = package._it_runs_argv(
            [sys.executable, "-c", "raise SystemExit(1)"])
        self.assertFalse(worked)
        self.assertIn("exit code 1", why)

    def test_a_program_that_answers_something_else_is_refused(self):
        """Exit zero is not enough -- it has to be ajna answering."""
        worked, why = package._it_runs_argv(
            [sys.executable, "-c", "print('hello')"])
        self.assertFalse(worked)
        self.assertIn("not a version", why)

    def test_a_real_answer_is_accepted(self):
        worked, why = package._it_runs_argv(
            [sys.executable, "-c", "print('ajna 0.1.0 (build source)')"])
        self.assertTrue(worked, why)
        self.assertIn("ajna", why)
